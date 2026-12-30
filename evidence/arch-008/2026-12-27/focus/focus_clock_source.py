"""Isolated read-only clock check, resumable within the approved closed historical period."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from importlib.metadata import version
import fcntl
import argparse
import subprocess
import sys
import time
import resource

from focus_clock import (
    CU,
    SET,
    DATA,
    DIR,
    HERE,
    DAYS,
    TIMES,
    batches,
    until,
    market,
    src,
    read,
    require,
    project,
    triggers,
)
from focus_rules import WORK, publish
from focus_source import archive, part

MANIFEST = DIR / "source.json"


def authorized():
    require(SET["kind"] == "CLOSED_ARCHIVE" and SET["product"] == CU and version("tqsdk") == "3.10.2", "HISTORY_ONLY")
    require(
        not any((base / name).exists() for base in (WORK, DIR, WORK / "history") for name in ("BLOCKED", "PAUSE")),
        "STOP",
    )
    market.check_use(DAYS[-1], SET["kind"], datetime.now(UTC))


def signature():
    return {
        k: src.digest(HERE / k)
        for k in ("focus_clock_source.py", "clock-plan.json", "focus_clock.py", "collection.json")
    }


def worker(n):
    require(not DATA.exists() and signature() == read(MANIFEST), "ARCHIVED")
    authorized()
    indices = batches()[n]
    last = max(map(until, indices))
    pace = src.Pacer()
    with market.history(DAYS[last], SET["kind"]) as api:
        body = project(indices, api, pace)
    pace.pace()
    authorized()
    publish(part(DIR, n), dict(index=n, **body))


def fetch(n):
    path = part(DIR, n)
    receipt = DIR / f"{n:02}.done.json"
    if receipt.is_file():
        require(read(receipt)["digest"] == src.digest(path) and read(path)["index"] == n, "STALE")
        return
    require(not path.exists(), "UNSEALED")
    start = datetime.now(UTC)
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-B", __file__, "--worker", str(n)],
            timeout=420,
            check=False,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
        )
        if result.returncode == 0:
            break
        for line in result.stdout.splitlines():
            if " STOP " in line:
                src.log("stop", line)
        if "denial_or_quota True" in result.stdout:
            publish(DIR / "BLOCKED", b"History authorization review required.\n")
            raise ValueError("PROVIDER_DENIED")
        require(
            attempt == 1
            and not path.exists()
            and any(w in result.stdout for w in ("Timeout", "ConnectionClosed", "ConnectionReset")),
            "CLOCK_STOP",
        )
        time.sleep(8)
    body = read(path)
    require(body["index"] == n, "INDEX")
    rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // (1048576 if sys.platform == "darwin" else 1024)
    last = datetime.now(UTC)
    publish(
        receipt,
        dict(
            index=n,
            started=start.isoformat(),
            ended=last.isoformat(),
            peak_mib=rss,
            attempts=attempt,
            digest=src.digest(path),
        ),
    )
    src.log("matched", n + 1, len(batches()), body["coverage"]["matched"], "peak_mib", rss)


def validate(data):
    require(data["inputs"] == signature() and len(data["parts"]) == len(batches()), "CLOCK_FILES")
    total = Counter()
    for n, meta in enumerate(data["parts"]):
        require(meta["index"] == n and meta["coverage"]["signals"] == len(batches()[n]), "CLOCK_RECEIPT")
        total.update(meta["coverage"])
    signals = triggers()
    require(
        total == Counter(data["coverage"])
        and total["signals"] == SET["signals"]
        and total["matched"] == 2 * len(signals),
        "RECONCILIATION",
    )
    require(sorted(data["entries"]) == [DAYS[i] for i in signals], "SIGNAL_DAYS")
    for i in signals:
        rows = data["entries"][DAYS[i]]
        require(len(rows) == len(TIMES), "MINUTE_COUNT")
        for slot, v in zip(TIMES, rows, strict=True):
            if isinstance(v, str):
                require(v in ("empty", "band"), "NOT_TRADEABLE")
            else:
                require(
                    v["start"] == market.minute(DAYS[i], slot)
                    and v["start"] <= v["end"]
                    and i + len(v["marks"]) - 1 <= until(i)
                    and v["through"] == DAYS[i + len(v["marks"]) - 1],
                    "CLOCK_MARKS",
                )
    src.log("minute check", dict(total))


def run(collect=False):
    if DATA.exists() or not collect:
        validate(read(DATA))
        return
    archive()
    DIR.mkdir(exist_ok=True, parents=True)
    with (DIR / "read.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if DATA.exists():
            validate(read(DATA))
            return
        authorized()
        publish(MANIFEST, signature())
        src.log("targeted minute audit", len(batches()), "spans")
        coverage = Counter()
        entries = {}
        records = []
        for n, indices in enumerate(batches()):
            authorized()
            fetch(n)
            row = read(part(DIR, n))
            require(sorted(row["entries"]) == [DAYS[i] for i in indices], "MATCHED_SIGNAL")
            records.append(dict(coverage=row["coverage"], **read(DIR / f"{n:02}.done.json")))
            coverage.update(row["coverage"])
            entries.update(row["entries"])
        body = dict(inputs=read(MANIFEST), parts=records, coverage=coverage, entries=entries)
        validate(body)
        publish(DATA, body)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--worker", type=int, choices=range(len(batches())))
    g.add_argument("--collect", action="store_true")
    g.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.worker is not None:
        src.scoped(lambda: worker(a.worker))
    elif a.collect:
        src.scoped(lambda: run(True))
    else:
        run()
