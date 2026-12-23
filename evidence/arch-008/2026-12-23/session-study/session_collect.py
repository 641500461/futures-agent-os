"""Serial, paced native feed pass. Retain only derived observations and integer cash paths."""

from __future__ import annotations
import argparse
from datetime import UTC, datetime
import fcntl
from importlib.metadata import version
import subprocess
import sys
import time
import numpy as np

from session_source import (
    STUDY,
    STAGE,
    PREVIOUS,
    SWING,
    USE,
    PRODUCTS,
    FIRST,
    LAST,
    PEER,
    SIGNS,
    minute,
    grid,
    src,
    history,
    read,
    publish,
    require,
)
from panel import COUNT
from fine_ledger import aggregate
from verify_five import intervals, window
from specialized_inputs import signature
from session_inputs import eligible
from session_rules import get_votes
from session_paths import matched

DEST = STAGE / "receipts"
FEATURES = "day q short old first restart night late am am_v af af_v reopen centre prior_v node move load hot flow week trend d3 d5 rel eff m1 m5 wdist".split()
TRAILING = "peer_move peer_day peer_af no_peer first_vote second_vote".split()


def vector(p, group, votes):
    own = group[p]
    ref = group.get(PEER[p])
    rel = [round(own[k] - ref[k], 5) if ref else 0 for k in ("move", "day", "af")]
    v = [own[key] for key in FEATURES] + rel + [int(not ref), *[val or 0 for val in votes]]
    require(len(v) == len(FEATURES) + len(TRAILING) and np.isfinite(v).all(), "FEATURES")
    return v


def binding():
    files = [
        STUDY / name
        for name in (
            "use.json",
            "strategy.json",
            "session_collect.py",
            "session_source.py",
            "session_inputs.py",
            "session_paths.py",
            "session_rules.py",
        )
    ]
    files += [SWING / "fine_ledger.py", PREVIOUS / "verify_five.py", PREVIOUS / "subbar-collection.json"]
    require(signature() == read(PREVIOUS / "collection.json")["lineage"], "PREVIOUS_SERIES_CHANGED")
    return {f.name: src.digest(f) for f in files}


def guard(n):
    require(0 <= n < len(intervals()) and USE["first"] == FIRST and USE["last"] == LAST, "WINDOW")
    require(
        USE["task"] == "ARCH-008" and USE["use"] == ["RESEARCH", "BACKTEST"] and USE["from_provider"] == [300, 86400],
        "PURPOSE",
    )
    require(
        USE["local_only"]
        and USE["stop_on_denial"]
        and not any(USE[k] for k in ("raw_persistence", "redistribution", "order_authority", "simulation_promotion")),
        "ACCESS",
    )
    require(
        datetime.fromisoformat(USE["recorded"]) <= datetime.now(UTC) and version("tqsdk") == USE["version"] == "3.10.2",
        "SUPPLIER",
    )
    require(not (STAGE / "PAUSE").exists() and not (STAGE / "BLOCKED").exists(), "STOPPED")


def front(x):
    # Active main only, plus the old delivery on the first day the new symbol is known.
    return {
        (p, s): {i for i in ids if x.primary(i, p) == s or (i > x.lo and x.primary(i - 1, p) == s)}
        for (p, s), ids in x.keys().items()
        if any(x.primary(i, p) == s or (i > x.lo and x.primary(i - 1, p) == s) for i in ids)
    }


def fetch(x, api, pace):
    raw = {}
    previous = {}
    keys = front(x)
    src.specs(api, {s: p for p, s in keys})
    upper = minute(x.days[-1], 901)
    pace.pace()
    for (p, s), active in sorted(keys.items()):
        left = min(active)
        count = len(x.days) - left
        requested = (count + 9) * COUNT.get(p, 23) * 3
        require(requested <= 10000, "BATCH_SIZE")
        start = minute(x.days[max(0, left - 61)])
        lower = minute(x.days[max(0, left - 6)])
        daily = src.bars(api.get_kline_serial(s, 86400, data_length=count + 66), start, upper, 86400)
        fine = src.bars(api.get_kline_serial(s, 300, data_length=requested), lower, upper, 300)
        require(len(fine) % 3 == 0, "UNBALANCED_GRID")
        source = {}
        quarters = []
        for pos in range(0, len(fine), 3):
            chunk = fine[pos : pos + 3].tolist()
            bar = aggregate(chunk)
            source[bar[0]] = chunk
            quarters.append(bar)
        previous[p, s] = {r[0]: r for r in quarters}
        x.record(p, s, active, daily, np.array(quarters, dtype=np.int64).reshape(-1, 8))
        for i in active:
            bars = x.bars.get((i, p, s))
            if not bars:
                continue
            part = [r for b in bars for r in source[b[0]]]
            d = x.days[i]
            step = grid(p, d)
            require(all(z % step == 0 for r in part if r[6] for z in r[2:6]), "FIVE_TICK")
            raw[i, p, s] = part
            if x.lo <= i < x.hi and x.primary(i, p) == s:
                x.stats[p]["main5"] += len(part)
                x.stats[p]["empty5"] += sum(not b[6] for b in part)
        pace.pace()
    return raw, previous


def projections(x, raw, previous, pace):
    first, last, _ = x.bounds()
    result = {p: [] for p in PRODUCTS}
    for i in range(x.lo, x.hi):
        d = x.days[i]
        groups, edges, reasons = eligible(x, i, raw, previous)
        for p in PRODUCTS:
            s = x.primary(i, p)
            if not s:
                continue
            why = reasons[p]
            x.stats[p][why] += 1
            slots = []
            for n, group in enumerate(groups):
                if p not in group:
                    slots.append(None)
                    continue
                votes = get_votes(p, n, group)
                side = [matched(x, raw, p, s, i, n, a, edges[p, n]) for a in SIGNS]
                slots.append([votes, vector(p, group, votes), *side])
                x.stats[p]["slots"] += 1
            result[p].append([d, s, why, slots])
        if (i - x.lo) % 4 == 3:
            pace.pace()
    prior_counts = read(PREVIOUS / "subbar-collection.json")["batches"]
    n = next(k for k, r in enumerate(intervals()) if r[0] == x.lo)
    for p in PRODUCTS:
        t = x.stats[p]
        require(
            t["main_days"] == len(result[p])
            and t["main5"] == 3 * t["main_bars"] == prior_counts[n]["counts"][p]["main5"],
            "FIVE_COVERAGE",
        )
    return dict(first=first, last=last, coverage=x.stats, series=result)


def data_file(n):
    return DEST / f"{n:02}.json.gz"


def execute(n):
    guard(n)
    require(read(DEST / "sources.json") == binding(), "SOURCE_DRIFT")
    pace = src.Pacer()
    x = window(n)
    src.log("begin", n, *x.bounds())
    with history(x.days[-1], "CLOSED_ARCHIVE") as api:
        raw, previous = fetch(x, api, pace)
    result = projections(x, raw, previous, pace)
    publish(data_file(n), result)
    pace.pace()
    src.log("sealed", n, sum(t["main5"] for t in x.stats.values()))


def collect(through):
    require(0 < through <= len(intervals()), "RANGE")
    DEST.mkdir(parents=True, exist_ok=True)
    with (DEST / "read.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inputs = binding()
        publish(DEST / "sources.json", inputs)
        for n in range(through):
            guard(n)
            meta = DEST / f"{n:02}.done.json"
            if meta.exists():
                require(data_file(n).is_file() and read(meta)["index"] == n, "INCOMPLETE")
                continue
            require(not data_file(n).exists(), "UNSEALED")
            started = datetime.now(UTC)
            for attempt in (1, 2):
                require(binding() == inputs, "INPUTS_CHANGED")
                try:
                    r = subprocess.run(
                        [sys.executable, "-B", str(STUDY / "session_collect.py"), "--batch", str(n)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        stdin=subprocess.DEVNULL,
                        text=True,
                        timeout=720,
                    )
                except subprocess.TimeoutExpired:
                    src.log("timeout", n, attempt)
                    if attempt == 2 or data_file(n).exists():
                        raise
                    continue
                for line in r.stdout.splitlines():
                    if any(k in line for k in (" STOP ", " begin ", " sealed ", "_check ", "_gap ")):
                        src.log(n, line)
                if not r.returncode:
                    break
                if "denial_or_quota True" in r.stdout:
                    publish(STAGE / "BLOCKED", b"Provider denied access or quota. Stop and review locally.\n")
                    raise ValueError("PROVIDER_PAUSE")
                if attempt == 2 or not any(k in r.stdout for k in ("Timeout", "ConnectionClosed", "ConnectionReset")):
                    raise ValueError("INCOMPLETE_READ")
                time.sleep(8)
            require(binding() == inputs, "INPUTS_CHANGED")
            data = read(data_file(n))
            publish(
                meta,
                dict(
                    index=n,
                    first=data["first"],
                    last=data["last"],
                    stats=data["coverage"],
                    started=started.isoformat(timespec="seconds"),
                    seconds=round((datetime.now(UTC) - started).total_seconds(), 2),
                    attempts=attempt,
                ),
            )
            src.log("done", n + 1, "of", len(intervals()), data["last"])


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    choose = arg.add_mutually_exclusive_group(required=True)
    choose.add_argument("--through", type=int)
    choose.add_argument("--batch", type=int)
    opt = arg.parse_args()
    src.scoped(lambda: execute(opt.batch) if opt.batch is not None else collect(opt.through))
