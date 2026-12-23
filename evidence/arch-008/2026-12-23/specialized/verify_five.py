"""Rebuild the signal quarter from native 5m data and execute only precommitted votes."""

from __future__ import annotations
import argparse
from collections import Counter
import fcntl
import subprocess
import sys
from time import monotonic
from datetime import datetime, UTC
import numpy as np

from market_scope import HERE, WORK, PRODUCTS, SWING, history, src, minute, prior, read, publish, require
from specialized_inputs import signature
from panel import Panel, batches
from contracts import setup
from specialized_rules import studies
from fine_ledger import aggregate
from subbar import fine_path

DST = WORK / "subbars"
CASES = ("base", "stress", "delay", "combined", "thin")
SOURCES = ("verify_five.py", "subbar.py", "execution-check.json")


def fingerprint():
    return {
        **signature(),
        **{s: src.digest(HERE / s) for s in SOURCES},
        "settlement": src.digest(SWING / "fine_ledger.py"),
    }


def intervals():
    days = prior.dates()[0]
    out = []
    for year in prior.YEARS:
        rows = [i for i, d in enumerate(days) if d[:4] == str(year)]
        for k in range(4):
            a = rows[0] + len(rows) * k // 4
            b = rows[0] + len(rows) * (k + 1) // 4
            out.append((a, b, min(b + 12, rows[-1] + 1), rows[-1]))
    require([i for a, b, _, _ in out for i in range(a, b)] == list(range(len(days))), "SUBBAR_WINDOW")
    return out


def load_slice(a, b):
    days = prior.dates()[0]
    seq = []
    for n, (lo, hi, _, _) in enumerate(batches()):
        if hi <= a or lo >= b:
            continue
        name = f"{n:02}.json.gz"
        path = HERE / "receipts" / name
        if not path.exists():
            path = WORK / "calendar-windows" / name
            require(
                (path.parent / f"{n:02}.done.json").is_file() and read(path.parent / "inputs.json") == signature(),
                "NOT_CLOSED_YET",
            )
        seq.extend(r for r in read(path)["series"] if days[a] <= r["day"] <= days[b - 1])
    require([r["day"] for r in seq] == list(days[a:b]), "MISSING_DECISION")
    return seq


def window(n):
    days, front = prior.dates()
    a, b, end, last = intervals()[n]
    mapping = {d: {p: front[p][d][0] for p in PRODUCTS if d in front[p]} for d in days[:end]}
    width = {(i, p): front[p][d][1] for i, d in enumerate(days[:end]) for p in PRODUCTS if d in front[p]}
    return Panel(days[:end], mapping, a, b, {last}, width)


def gather(x, api, pace):
    raw = {}
    keys = x.keys()
    src.specs(api, {s: p for p, s in keys})
    upper = minute(x.days[-1], 901)
    for (p, s), active in sorted(keys.items()):
        left = min(active)
        length = len(x.days) - left
        request = 3 * (length + 4) * {"SHFE.cu": 31, "SHFE.au": 37, "DCE.lh": 15}.get(p, 23)
        require(request <= 10000, "SERIAL_LIMIT")
        lower = minute(x.days[max(0, left - 1)])
        daily = src.bars(api.get_kline_serial(s, 86400, data_length=length + 6), lower, upper, 86400)
        native = src.bars(api.get_kline_serial(s, 300, data_length=request), lower, upper, 300)
        by_time = {}
        require(len(native) % 3 == 0, "NON_QUARTER")
        quarters = []
        for ix in range(0, len(native), 3):
            part = native[ix : ix + 3].tolist()
            q = aggregate(part)
            by_time[q[0]] = part
            quarters.append(q)
        x.record(p, s, active, daily, np.array(quarters, dtype=np.int64).reshape(-1, 8))
        for i in active:
            bars = x.bars.get((i, p, s))
            if bars:
                raw[i, p, s] = {r[0]: by_time[r[0]] for r in bars}
        pace.pace()
    return raw


def diff(x, five, seq, pace):
    edits = []
    counts = {p: Counter() for p in PRODUCTS}
    for i, row in enumerate(seq, start=x.lo):
        require(row["day"] == x.days[i], "SUBBAR_DATE")
        for p in PRODUCTS:
            for study in studies(p):
                rec = row["events"].get(p, {}).get(study.key)
                if not rec:
                    continue
                k = setup(x, i, p, study, rec["side"], None)
                require(
                    k.risk == rec["risk"] and k.reserve == rec["reserve"] and list(k.symbols) == rec["months"],
                    "RISK_REBUILD",
                )
                for delay, variant in enumerate(("base", "delay")):
                    path = fine_path(x, five, i, k, study.days, delay)
                    old = rec["paths"][variant]
                    c = counts[p]
                    c["projections"] += 1
                    if old == path:
                        c["same"] += 1
                        continue
                    changed = dict(day=row["day"], product=p, key=study.key, case=variant, update=path)
                    if isinstance(old, str) or isinstance(path, str):
                        c["admission_or_unresolved"] += 1
                        if isinstance(old, dict) and path == "empty":
                            c["no_open_5m"] += 1
                    elif old["marks"] != path["marks"] or old["costs"] != path["costs"]:
                        c["economics"] += 1
                    else:
                        c["metadata"] += 1
                    edits.append(changed)
        if i % 5 == 0:
            pace.pace()
    for p in PRODUCTS:
        counts[p]["main5"] = x.stats[p]["main_bars"] * 3
        counts[p]["later5"] = x.stats[p]["later_bars"] * 3
    return counts, edits


def part(n):
    return DST / f"{n:02}.json.gz"


def worker(n):
    x = window(n)
    seq = load_slice(x.lo, x.hi)
    pace = src.Pacer()
    with history(x.days[-1], "CLOSED_ARCHIVE") as api:
        fine = gather(x, api, pace)
    counts, edits = diff(x, fine, seq, pace)
    publish(part(n), dict(first=x.days[x.lo], last=x.days[x.hi - 1], counts=counts, edits=edits))
    pace.pace()


def collect(through):
    DST.mkdir(parents=True, exist_ok=True)
    with (DST / "read.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stable = fingerprint()
        publish(DST / "inputs.json", stable)
        for n, (a, b, _, _) in enumerate(intervals()):
            if n >= through:
                break
            record = DST / f"{n:02}.done.json"
            if record.exists():
                require(part(n).exists() and read(record)["index"] == n, "PARTIAL_RESULT")
                continue
            load_slice(a, b)
            require(stable == fingerprint(), "AUDIT_INPUTS")
            start = monotonic()
            at = datetime.now(UTC).isoformat()
            for trial in (1, 2):
                try:
                    r = subprocess.run(
                        [sys.executable, "-B", str(HERE / "verify_five.py"), "--worker", str(n)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        timeout=720,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    if trial == 2:
                        raise
                    continue
                if r.returncode == 0:
                    break
                for ln in r.stdout.splitlines():
                    if any(word in ln for word in (" STOP ", "_check ", "_gap ")):
                        src.log("audit", n, ln)
                if (
                    trial == 2
                    or "denial_or_quota True" in r.stdout
                    or not any(word in r.stdout for word in ("Timeout", "ConnectionClosed", "ConnectionReset"))
                ):
                    raise ValueError("AUDIT_STOP")
            require(stable == fingerprint(), "AUDIT_DRIFT")
            result = read(part(n))
            publish(
                record,
                dict(
                    index=n,
                    first=result["first"],
                    last=result["last"],
                    counts=result["counts"],
                    started=at,
                    attempts=trial,
                    elapsed=round(monotonic() - start, 1),
                ),
            )
            src.log("five", n + 1, "of", len(intervals()), result["last"])
        if through == len(intervals()):
            assemble()


def assemble():
    require(fingerprint() == read(DST / "inputs.json"), "AUDIT_VERSION")
    edits = []
    reads = []
    days = prior.dates()[0]
    for n, (a, b, _, _) in enumerate(intervals()):
        record = read(DST / f"{n:02}.done.json")
        item = read(part(n))
        require(
            (item["first"], item["last"]) == (days[a], days[b - 1]) and item["counts"] == record["counts"],
            "FINE_BINDING",
        )
        edits.extend(item["edits"])
        reads.append(record)
    publish(HERE / "subbar-edits.json.gz", edits)
    publish(HERE / "subbar-collection.json", dict(inputs=fingerprint(), batches=reads))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument("--through", type=int, choices=range(1, len(intervals()) + 1))
    command.add_argument("--worker", type=int, choices=range(len(intervals())))
    args = parser.parse_args()
    if args.worker is not None:
        src.scoped(lambda: worker(args.worker))
    else:
        src.scoped(lambda: collect(args.through))
