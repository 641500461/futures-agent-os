"""One local closed-market reader per quarter. Reproduction uses only derived observations."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime
import fcntl
import resource
import signal
import subprocess
import sys
import time

from five_rules import (
    DAYS,
    YEARS,
    PP,
    PRODUCTS,
    IDEAS,
    PRIMARY,
    PRIORITY,
    HERE,
    PREV,
    ROOT,
    PLAN,
    RUNTIME,
    relative,
    augment,
    decide,
    old,
    require,
    read,
    publish,
    src,
    prior,
    market,
    source,
    outpath,
)
from five_paths import propose
import rotation_source as ref
from spread_collect import gather, check, part
from spread_signals import sample

BATCHES = tuple(cell[:4] for cell in ref.CELLS[::2])
require(
    len(BATCHES) == 24 and all(a[:4] == b[:4] for a, b in zip(ref.CELLS[::2], ref.CELLS[1::2], strict=True)), "BATCHES"
)
STAGE = RUNTIME / "history"
SAVED = HERE / "receipts"
INDEX = HERE / "collection.json"
DECISIONS = HERE / "decisions"


def provenance():
    files = [HERE / k for k in ("strategy.txt", "strategy.json", "five_rules.py", "five_paths.py", "five_source.py")]
    files.extend([PREV / "collection.json", source.SPECIAL / "use.json", src.RULES, *[outpath(y) for y in YEARS]])
    return {str(f.relative_to(ROOT)): src.digest(f) for f in files}


def allowed():
    check()
    require(PLAN["inputs"] == old.PLAN["inputs"] and PLAN["inputs"]["seconds"] == [300, 86400], "PROVIDER")
    require(not any((f / k).exists() for f in (RUNTIME, STAGE) for k in ("PAUSE", "BLOCKED")), "PAUSED")
    require(datetime.fromisoformat(PLAN["recorded"]) <= datetime.now(UTC), "PLAN_TIME")


def create(n):
    lo, hi, end, last = BATCHES[n]
    labels = prior.dates()[1]
    days = DAYS[:end]
    front = {d: {p: labels[p][d][0] for p in PRODUCTS if d in labels[p]} for d in days}
    width = {(i, p): labels[p][d][1] for i, d in enumerate(days) for p in PRODUCTS if d in labels[p]}
    x = ref.Rotation(days, front, lo, hi, {last}, width)
    x.group = PRODUCTS
    for p in PRODUCTS:
        if p != PP:
            for i in range(lo, hi):
                if x.primary(i, p):
                    x.daily[p, x.codes(i, p)[1]] = {}
    return x


def assemble(x, tape, pace):
    seq = relative(int(DAYS[x.lo][:4]))
    rows = []
    for i in range(x.lo, x.hi):
        day = DAYS[i]
        out = {}
        for p in PRODUCTS:
            stats = x.stats[p]
            frame = sample(x, i, p)
            if isinstance(frame, str):
                out[p] = frame
                stats["skip_" + frame] += 1
                continue
            a, b, z = frame
            require(p != PP or b is not None, "PP_TERM")
            history = [x.daily[p, a.symbol][market.minute(q)] for q in DAYS[i - 61 : i]]
            after = [v for v in x.bars[i, p, a.symbol] if 600 <= v[0] - market.minute(day) < 690]
            require([v[0] - market.minute(day) for v in after] == list(old.AFTER), "AFTER")
            facts = old.observe(p, a, b, z, history[-1], after, day, DAYS[i - 1])
            extra = augment(p, a, history, z, seq, i)
            signals = decide(p, facts, extra)
            items = sorted(set(signals.values()))
            events = [propose(x, tape, i, a, after, v, extra) for v in items]
            out[p] = dict(facts=facts, extra=extra, events=events)
            stats["ready"] += 1
            stats.update(signals.keys())
            stats["decisions"] += len(events)
        rows.append(dict(day=day, markets=out))
        if i % 3 == 0:
            pace.pace()
    return dict(series=rows, bounds=x.bounds(), coverage={p: x.stats[p] for p in PRODUCTS})


def unpack(p, record):
    if isinstance(record, str):
        return None
    signs = decide(p, record["facts"], record["extra"])
    unique = sorted(set(signs.values()))
    require(len(unique) == len(record["events"]), "DECISION_COUNT")
    return {k: record["events"][unique.index(v)] for k, v in signs.items()}


def validate(n, doc):
    lo, hi, end, _ = BATCHES[n]
    require(doc["index"] == n and doc["bounds"] == [DAYS[lo], DAYS[hi - 1], DAYS[end - 1]], "BOUNDS")
    require([r["day"] for r in doc["series"]] == list(DAYS[lo:hi]), "DATES")
    previous = [read(part(PREV / "receipts", 2 * n + h))["series"] for h in (0, 1)]
    counts = {p: Counter() for p in PRODUCTS}
    matches = Counter()
    for a, b, r in zip(*previous, doc["series"], strict=True):
        day = r["day"]
        require(day == a["day"] == b["day"] and set(r["markets"]) == set(PRODUCTS), "SYNC")
        old_values = {**a["markets"], **b["markets"]}
        for p, record in r["markets"].items():
            tally = counts[p]
            other = old_values[p]
            if isinstance(record, str):
                require(record == other, "SAME_AVAILABILITY")
                tally["skip_" + record] += 1
                continue
            require(record["facts"] == other["facts"], "SAME_DECISION_FACTS")
            intents = decide(p, record["facts"], record["extra"])
            menu = unpack(p, record)
            reference = ref.unpack(p, other)
            tally["ready"] += 1
            tally["decisions"] += len(record["events"])
            tally.update(menu.keys())
            for k in IDEAS[p].keys() & old.RULES[p].keys():
                require((k in menu) == (k in reference), "CONTROL_SIGNAL")
                if k in menu:
                    v = reference[k]
                    require(
                        all(menu[k][key] == z for key, z in v.items() if key != "paths")
                        and all(menu[k]["paths"][key] == z for key, z in v["paths"].items()),
                        "CONTROL_PATH",
                    )
                    matches[p] += 1
            for key, event in menu.items():
                it = intents[key]
                require(
                    (event["side"], event["cut"], event["age"], event["exit"], event["branch"])
                    == (it.side, it.cut, it.age, it.exit, it.leg),
                    "DIRECTION",
                )
                require(
                    event["months"] == [prior.lots(p, day)[0]]
                    and event["products"] == [p]
                    and event["risk"] > event["distance"] + event["buffer"] > 0
                    and event["reserve"] > 0,
                    "TERMS",
                )
                paths = event["paths"]
                require(
                    set(paths)
                    == {"base", "delay", "shorter", "longer", "quarter", "reverse"}
                    | ({"plus5", "plus10"} if p in PRIORITY else set()),
                    "VARIANTS",
                )
                for case, path in paths.items():
                    if isinstance(path, str):
                        require(path in ("band", "empty"), "INCOMPLETE")
                        continue
                    start = old.entry(it.cut, int(case == "delay")) + {"plus5": 5, "plus10": 10}.get(case, 0)
                    require(
                        path["start"] == market.minute(day, start)
                        and start >= it.cut + 15
                        and path["start"] <= path["end"]
                        and day <= path["through"] <= DAYS[end - 1],
                        "EXECUTION_CLOCK",
                    )
                    if case == "base":
                        require(len(path["trace"]) == len(path["marks"]), "DRILLDOWN")
                    if path["reason"] in ("day", "fade", "shield"):
                        require(path["end"] >= market.minute(path["through"], 885), "EXIT_BEFORE_DECISION")
                    if it.exit == "day":
                        require(path["through"] == day, "DAY_ONLY")
    for p, c in counts.items():
        t = doc["coverage"][p]
        require(all(t.get(k, 0) == v for k, v in c.items()) and all(c[k] == t.get(k, 0) for k in IDEAS[p]), "COUNT")
    return matches


def history(year=2027, staged=False):
    require(year in (*YEARS[2:], YEARS[-1] + 1), "PREFIX")
    path = STAGE if staged else SAVED
    series = []
    meta = None if staged else read(INDEX)
    for n, (lo, hi, end, _) in enumerate(BATCHES):
        if int(DAYS[lo][:4]) >= year:
            break
        require(int(DAYS[end - 1][:4]) < year, "FUTURE_PARTITION")
        doc = part(path, n)
        item = read(STAGE / f"{n:02}.done.json") if staged else meta["parts"][n]
        require(item["index"] == n and src.digest(doc) == item["digest"], "PARTITION")
        raw = read(doc)
        require([v["day"] for v in raw["series"]] == list(DAYS[lo:hi]), "ORDER")
        series.extend(raw["series"])
    require(tuple(v["day"] for v in series) == tuple(d for d in DAYS if int(d[:4]) < year), "PREFIX_CALENDAR")
    return series


def worker(n):
    signal.alarm(650)
    allowed()
    require(not INDEX.exists() and provenance() == read(STAGE / "inputs.json"), "RECEIPT_LOCK")
    x = create(n)
    pace = src.Pacer()
    with market.history(x.days[-1], "CLOSED_ARCHIVE") as api:
        tape = gather(x, api, pace)
    doc = assemble(x, tape, pace)
    allowed()
    pace.pace()
    publish(part(STAGE, n), dict(index=n, **doc))


def fetch(n):
    path = part(STAGE, n)
    meta = STAGE / f"{n:02}.done.json"
    if meta.exists():
        require(src.digest(path) == read(meta)["digest"], "STAGED")
        validate(n, read(path))
        return
    require(not path.exists(), "ORPHAN")
    lo, hi, _, _ = BATCHES[n]
    src.log("reading", n, DAYS[lo], DAYS[hi - 1])
    stamp = datetime.now(UTC)
    for attempt in (1, 2):
        proc = subprocess.run(
            [sys.executable, "-B", __file__, "--worker", str(n)],
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=675,
            text=True,
            check=False,
        )
        if not proc.returncode:
            break
        for line in proc.stdout.splitlines():
            if " STOP " in line:
                src.log("worker", line)
        if "denial_or_quota True" in proc.stdout:
            publish(STAGE / "BLOCKED", b"Provider access review required.\n")
            raise ValueError("DENIAL")
        require(
            attempt == 1
            and not path.exists()
            and any(q in proc.stdout for q in ("Timeout", "ConnectionClosed", "ConnectionReset")),
            "WORKER_STOP",
        )
        time.sleep(8)
    finish = datetime.now(UTC)
    matches = validate(n, read(path))
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // (1048576 if sys.platform == "darwin" else 1024)
    publish(
        meta,
        dict(
            index=n,
            digest=src.digest(path),
            started=stamp.isoformat(),
            closed=finish.isoformat(),
            attempts=attempt,
            peak_mib=peak,
            matched=matches,
        ),
    )
    src.log(
        "closed",
        n,
        "seconds",
        round((finish - stamp).total_seconds()),
        "peak_mib",
        peak,
        "controls",
        sum(matches.values()),
    )


def archive(verify=True):
    refmeta = read(PREV / "collection.json")
    meta = (
        read(INDEX)
        if verify
        else dict(
            inputs=read(STAGE / "inputs.json"), parts=[read(STAGE / f"{n:02}.done.json") for n in range(len(BATCHES))]
        )
    )
    require(len(meta["parts"]) == 24 and provenance() == meta["inputs"], "ARCHIVED_SOURCE")
    path = SAVED if verify else STAGE
    counts = {p: Counter() for p in PRODUCTS}
    matched = Counter()
    for n, item in enumerate(meta["parts"]):
        f = part(path, n)
        for j in (2 * n, 2 * n + 1):
            require(src.digest(part(PREV / "receipts", j)) == refmeta["parts"][j]["digest"], "OLD_SERIES")
        doc = read(f)
        controls = validate(n, doc)
        require(item["index"] == n and src.digest(f) == item["digest"] and controls == item["matched"], "STALE_RECEIPT")
        matched.update(controls)
        for p, s in doc["coverage"].items():
            counts[p].update(s)
    for p in PRODUCTS:
        prev = refmeta["coverage"][p]
        for role in ("main", "later") if p == PP else ("main",):
            for kind in ("days", "5m", "bars", "empty", "empty_5m"):
                k = role + "_" + kind
                require(counts[p][k] == prev.get(k, 0), "CHECK_COVERAGE")
        require(matched[p] > 0 and counts[p]["ready"] == prev["ready"] and counts[p][PRIMARY[p]] > 0, "READY")
    if not verify:
        for n in range(len(BATCHES)):
            publish(part(SAVED, n), part(path, n).read_bytes())
    publish(INDEX, dict(parts=meta["parts"], inputs=provenance(), coverage=counts, controls=matched), verify)
    print("Verified", len(DAYS), "trading dates and", sum(matched.values()), "control signals", flush=True)


def collect(limit):
    if INDEX.exists():
        return archive()
    STAGE.mkdir(parents=True, exist_ok=True)
    with (STAGE / "history.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        allowed()
        publish(STAGE / "inputs.json", provenance())
        for n in range(limit):
            allowed()
            if n >= 8 and n % 4 == 0:
                year = int(DAYS[BATCHES[n][0]][:4])
                require((DECISIONS / f"{year}.json").is_file(), "TRAIN_BEFORE_NEXT_PARTITION")
            fetch(n)
        if limit == len(BATCHES):
            archive(False)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true")
    g.add_argument("--collect-through", type=int, choices=range(1, 25))
    g.add_argument("--worker", type=int, choices=range(24))
    args = ap.parse_args()
    if args.check:
        archive()
    elif args.worker is not None:
        src.scoped(lambda: worker(args.worker))
    else:
        src.scoped(lambda: collect(args.collect_through))
