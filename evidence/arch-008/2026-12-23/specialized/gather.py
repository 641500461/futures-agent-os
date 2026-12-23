"""Finite, interruptible local-only native-data run. Persist derived cash projections once."""

from __future__ import annotations
import argparse
import fcntl
import sys
import subprocess
from datetime import datetime, UTC
from time import monotonic
from market_scope import HERE, WORK, SWING, PRODUCTS, history, read, publish, require, src, prior
from panel import archive, batches
from project_day import projections

FIXED = (
    "use.json",
    "strategy.json",
    "market_scope.py",
    "specialized_rules.py",
    "panel.py",
    "contracts.py",
    "project_day.py",
)
DEST = WORK / "calendar-windows"


def signature():
    return {
        **{v: src.digest(HERE / v) for v in FIXED},
        **{
            k: src.digest(SWING / k)
            for k in ("swing_features.py", "swing_rules.py", "swing_paths.py", "swing_base.py", "swing_tape.py")
        },
        **{p: src.digest(SWING / "tapes" / (p + ".json.gz")) for p in PRODUCTS},
        "prior": src.digest(prior.INTRADAY / "known.events.json.gz"),
        "rules": src.digest(src.RULES),
        "data": src.digest(prior.ORIGINAL / "sources.py"),
    }


def output(n):
    return DEST / f"{n:02}.json.gz"


def job(n):
    require(0 <= n < len(batches()), "INDEX")
    pace = src.Pacer()
    x = archive(n)
    with history(x.days[-1], "CLOSED_ARCHIVE") as api:
        x.load(api, pace)
    data = projections(x, pace, True)
    publish(output(n), data)
    pace.pace()
    src.log("complete", n, sum(v["main_days"] for v in x.stats.values()), "days")


def assemble(check=False):
    stable = signature()
    require(read(DEST / "inputs.json") == stable, "INPUTS_CHANGED")
    dates = prior.dates()[0]
    runs = []
    for n, (lo, hi, _, _) in enumerate(batches()):
        row = read(DEST / f"{n:02}.done.json")
        part = read(output(n))
        require([v["day"] for v in part["series"]] == list(dates[lo:hi]), "DATES")
        require(row["index"] == n and row["coverage"] == part["coverage"], "CONTENT")
        runs.append(row)
        publish(HERE / "receipts" / output(n).name, output(n).read_bytes(), check)
    publish(HERE / "collection.json", dict(lineage=stable, windows=runs), check)


def collect():
    DEST.mkdir(parents=True, exist_ok=True)
    with (DEST / "fetch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stable = signature()
        publish(DEST / "inputs.json", stable)
        for n in range(len(batches())):
            checkpoint = DEST / f"{n:02}.done.json"
            if checkpoint.exists():
                require(output(n).is_file() and read(checkpoint)["index"] == n, "INCOMPLETE")
                continue
            start, stamp = monotonic(), datetime.now(UTC).isoformat()
            require(stable == signature(), "ENGINE_CHANGED")
            for trial in (1, 2):
                try:
                    r = subprocess.run(
                        [sys.executable, "-B", str(HERE / "gather.py"), "--index", str(n)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        timeout=720,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    src.log("timeout", n, trial)
                    if trial == 2:
                        raise
                    continue
                for line in r.stdout.splitlines():
                    if any(k in line for k in (" window ", " complete ", " STOP ", "_check ", "_gap ", "_fault ")):
                        src.log(n, line)
                if not r.returncode:
                    break
                if (
                    trial == 2
                    or "denial_or_quota True" in r.stdout
                    or not any(k in r.stdout for k in ("Timeout", "ConnectionClosed", "ConnectionReset"))
                ):
                    raise ValueError("COLLECTION_PAUSED")
            require(stable == signature(), "ENGINE_CHANGED")
            q = read(output(n))
            publish(
                checkpoint,
                dict(
                    index=n,
                    first=q["first"],
                    last=q["last"],
                    coverage=q["coverage"],
                    started=stamp,
                    elapsed=round(monotonic() - start, 1),
                    attempts=trial,
                ),
            )
            src.log("checkpoint", n + 1, "of", len(batches()), q["last"])
        assemble()
        src.log("collection_pass", len(batches()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_mutually_exclusive_group(required=True)
    commands.add_argument("--collect", action="store_true")
    commands.add_argument("--index", type=int)
    commands.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.index is not None:
        src.scoped(lambda: job(args.index))
    elif args.check:
        assemble(True)
    else:
        src.scoped(collect)
