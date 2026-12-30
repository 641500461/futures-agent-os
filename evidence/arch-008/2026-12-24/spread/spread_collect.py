"""Bounded, serial and optional native pass. No calls from offline validation or weekly maintenance."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, UTC
import fcntl
from importlib.metadata import version
import resource
import signal
import subprocess
import sys
import time
import numpy as np

from spread_source import HERE, SPECIAL, ROOT, WORK, PRODUCTS, YEARS, DAYS, market, prior, src, read, publish, require
from spread_signals import sample, candidates, KEYS, STATS, DESIGN
from spread_paths import proposal
from fine_ledger import aggregate
from panel import Panel
from specialized_inputs import signature

STAGE = WORK / "native"
DEST = HERE / "receipts"
USAGE = read(HERE / "use.json")


def inputs():
    files = [
        HERE / s
        for s in (
            "strategy.txt",
            "strategy.json",
            "rules.json",
            "use.json",
            "spread_source.py",
            "spread_signals.py",
            "spread_paths.py",
            "spread_collect.py",
        )
    ]
    files += [
        SPECIAL / "specialized_inputs.py",
        market.SWING / "fine_ledger.py",
        market.SWING / "native.py",
        prior.INTRADAY / "riskbase.py",
    ]
    return {**signature(), **{f.relative_to(ROOT).as_posix(): src.digest(f) for f in files}}


def check():
    a = USAGE
    now = datetime.now(UTC)
    require(
        a["task"] == "ARCH-008" and a["use"] == ["RESEARCH", "BACKTEST"] and a["durations"] == [300, 86400],
        "HISTORY_SCOPE",
    )
    require(tuple(a["products"]) == PRODUCTS and (a["first"], a["last"]) == (DAYS[0], DAYS[-1]), "RESEARCH_UNIVERSE")
    require(
        a["local_only"]
        and not any(a[k] for k in ("raw_persistence", "order_authority", "simulation_promotion", "redistribution")),
        "PRIVATE",
    )
    require(
        version("tqsdk") == a["sdk"] == "3.10.2" and datetime.fromisoformat(a["recorded"]) <= now, "HISTORY_VERSION"
    )
    require(not any((base / q).exists() for base in (STAGE, WORK) for q in ("BLOCKED", "PAUSE")), "PAUSE")
    market.check_use(DAYS[-1], "CLOSED_ARCHIVE", now)


def windows():
    limit = max(d[2] for d in DESIGN.values()) * 5 // 4
    cells = []
    for year in YEARS:
        idx = [i for i, d in enumerate(DAYS) if d.startswith(str(year))]
        for k in range(4):
            lo = idx[0] + len(idx) * k // 4
            hi = idx[0] + len(idx) * (k + 1) // 4
            end = min(hi + limit, idx[-1] + 1)
            require((end - lo + 4) * 3 * max(market.COUNT.values()) <= 10000, "WINDOW_SIZE")
            cells.append((lo, hi, end, idx[-1]))
    require([i for a, b, _, _ in cells for i in range(a, b)] == list(range(len(DAYS))), "WINDOW_SHAPE")
    return cells


def panel(n):
    lo, hi, extent, last = windows()[n]
    days = DAYS[:extent]
    key = prior.dates()[1]
    front = {d: {p: key[p][d][0] for p in PRODUCTS if d in key[p]} for d in days}
    width = {(i, p): key[p][d][1] for i, d in enumerate(days) for p in PRODUCTS if d in key[p]}
    return Panel(days, front, lo, hi, {last}, width)


def gather(x, api, pace):
    fine = {}
    keys = x.keys()
    src.specs(api, {s: p for p, s in keys})
    upper = market.minute(x.days[-1], 901)
    for (p, s), active in sorted(keys.items()):
        left = min(active)
        length = len(x.days) - left
        size = (length + 4) * 3 * market.COUNT.get(p, 23)
        require(size <= 10000 and length + 66 <= 10000, "REQUEST_SIZE")
        lower = market.minute(x.days[max(0, left - 61)])
        prev = market.minute(x.days[max(0, left - 1)])
        daily = src.bars(api.get_kline_serial(s, 86400, data_length=length + 66), lower, upper, 86400)
        raw = src.bars(api.get_kline_serial(s, 300, data_length=size), prev, upper, 300)
        require(len(raw) % 3 == 0, "INCOMPLETE_QUARTER")
        quarters = []
        by_time = {}
        for m in range(0, len(raw), 3):
            parts = raw[m : m + 3].tolist()
            q = aggregate(parts)
            by_time[q[0]] = parts
            quarters.append(q)
        x.record(p, s, active, daily, np.asarray(quarters, dtype=np.int64).reshape(-1, 8))
        for i in active:
            rows = x.bars.get((i, p, s))
            day = x.days[i]
            if not rows:
                # If it could have been traded at decision time a bad subsequent session must stop the run.
                suffix = [by_time.get(market.minute(day, u), ()) for u in (540, 555, 570, 585)]
                require(not all(any(r[6] for r in arr) for arr in suffix), "EARLY_TRADABLE_MISSING")
                continue
            step = market.grid(p, day)
            selected = {r[0]: r for q in rows for r in by_time[q[0]] if r[6] > 0}
            require(
                list(selected) == sorted(selected) and all(v % step == 0 for t in selected.values() for v in t[2:6]),
                "FIVE_GRID",
            )
            fine[i, p, s] = selected
            if i < x.hi and s in x.codes(i, p):
                role = "main" if x.primary(i, p) == s else "later"
                x.stats[p][role + "_5m"] += 3 * len(rows)
                x.stats[p][role + "_empty_5m"] += 3 * len(rows) - len(selected)
        pace.pace()
    return fine


def decisions(x, five, pace):
    out = []
    for i in range(x.lo, x.hi):
        d = x.days[i]
        frame = {p: sample(x, i, p) for p in PRODUCTS}
        shots = {}
        for p in PRODUCTS:
            counts = x.stats[p]
            votes, second = candidates(p, frame)
            if not votes:
                counts["skip_" + frame[p]] += 1
                continue
            a, far, z = frame[p]
            counts["ready"] += 1
            counts["curve_ready"] += int(far is not None)
            counts["pair_ready"] += int("P1" in votes)
            events = {}
            for key, side in sorted(votes.items()):
                if side:
                    counts[key] += 1
                    events[key] = proposal(x, five, i, key, side, a, second[key])
            shots[p] = dict(signals=events, ready="".join(f for f in "PTQ" if f + "1" in votes), facts=z)
        out.append({"day": d, "markets": shots})
        if i % 3 == 0:
            pace.pace()
    for p, c in x.stats.items():
        require(c["main_days"] == sum(bool(x.primary(i, p)) for i in range(x.lo, x.hi)), "MISSED_DATE")
        require(c["ready"] + sum(v for k, v in c.items() if k.startswith("skip_")) == x.hi - x.lo, "VOTE_COUNT")
        require(all(c[r + "_bars"] * 3 == c[r + "_5m"] for r in ("main", "later")), "AGGREGATE")
    return out


def part(base, n):
    return base / f"{n:02}.json.gz"


def worker(n):
    signal.alarm(720)
    check()
    require(read(STAGE / "inputs.json") == inputs(), "INPUT_CHANGED")
    x = panel(n)
    pace = src.Pacer()
    with market.history(x.days[-1], "CLOSED_ARCHIVE") as api:
        five = gather(x, api, pace)
    series = decisions(x, five, pace)
    check()
    publish(part(STAGE, n), dict(index=n, bounds=x.bounds(), coverage=x.stats, series=series))
    pace.pace()


def collect(through):
    STAGE.mkdir(parents=True, exist_ok=True)
    with (STAGE / "source.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check()
        bound = inputs()
        publish(STAGE / "inputs.json", bound)
        for n, (lo, hi, end, _) in enumerate(windows()[:through]):
            check()
            path = part(STAGE, n)
            receipt = STAGE / f"{n:02}.done.json"
            if receipt.exists():
                require(path.is_file() and read(receipt)["index"] == n, "PARTIAL")
                continue
            require(not path.exists(), "UNSEALED")
            start = datetime.now(UTC)
            src.log("window", n, DAYS[lo], DAYS[hi - 1], DAYS[end - 1])
            for attempt in (1, 2):
                require(inputs() == bound, "INPUT_CHANGED")
                cmd = [sys.executable, "-B", str(HERE / "spread_collect.py"), "--worker", str(n)]
                result = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    timeout=750,
                    check=False,
                )
                if not result.returncode:
                    break
                for line in result.stdout.splitlines():
                    if any(tag in line for tag in (" STOP ", "_gap ", "_check ")):
                        src.log("read", line)
                if "denial_or_quota True" in result.stdout:
                    publish(STAGE / "BLOCKED", b"Source authorization check required.\n")
                    raise ValueError("AUTHORIZATION_REVIEW")
                require(
                    attempt == 1
                    and not path.exists()
                    and any(t in result.stdout for t in ("Timeout", "ConnectionClosed", "ConnectionReset")),
                    "FETCH_STOPPED",
                )
                time.sleep(8)
            require(path.exists() and read(path)["index"] == n, "NO_RESULT")
            stop = datetime.now(UTC)
            peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // (
                1048576 if sys.platform == "darwin" else 1024
            )
            publish(
                receipt, dict(index=n, start=start.isoformat(), stop=stop.isoformat(), attempts=attempt, peak_mib=peak)
            )
            src.log("closed", n, "seconds", round((stop - start).total_seconds()), "peak_mib", peak)


def assemble(verify=False):
    base = DEST if verify else STAGE
    info = read(HERE / "collection.json") if verify else {}
    content = info["batches"] if verify else [read(STAGE / f"{n:02}.done.json") for n in range(len(windows()))]
    required = inputs()
    require((info["inputs"] if verify else read(STAGE / "inputs.json")) == required, "INPUT_DRIFT")
    totals = {p: Counter() for p in PRODUCTS}
    known = []
    for n, (lo, hi, end, _) in enumerate(windows()):
        obj = read(part(base, n))
        require(
            obj["index"] == n == content[n]["index"] and obj["bounds"] == [DAYS[lo], DAYS[hi - 1], DAYS[end - 1]],
            "SEGMENT",
        )
        require([r["day"] for r in obj["series"]] == list(DAYS[lo:hi]), "DATES")
        for p, c in obj["coverage"].items():
            totals[p].update(c)
        known.extend(obj["series"])
        publish(part(DEST, n), obj, verify)
    require(
        len(content) == len(windows()) and len(known) == len(DAYS) and STATS["walks"] == len(PRODUCTS), "INCOMPLETE_RUN"
    )
    for p, c in totals.items():
        require(
            c["main_days"] == len(prior.dates()[1][p])
            and c["main_bars"] == sum(v // 15 for s, v in prior.dates()[1][p].values()),
            "CHECK_CALENDAR",
        )
        require(
            all(c[key] == sum(key in row["markets"].get(p, {}).get("signals", {}) for row in known) for key in KEYS),
            "RECOUNT",
        )
    publish(HERE / "collection.json", dict(inputs=required, batches=content, coverage=totals), verify)
    return known


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_mutually_exclusive_group(required=True)
    sub.add_argument("--worker", type=int, choices=range(len(windows())))
    sub.add_argument("--through", type=int, choices=range(1, len(windows()) + 1))
    sub.add_argument("--assemble", action="store_true")
    sub.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.worker is not None:
        src.scoped(lambda: worker(args.worker))
    elif args.through:
        src.scoped(lambda: collect(args.through))
    else:
        print(len(assemble(args.check)), "decision dates")
