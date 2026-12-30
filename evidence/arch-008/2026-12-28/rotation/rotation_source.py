"""Serial local historical K-line collection. Offline default verification has no quote or account client."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, UTC
import fcntl
import resource
import signal
import subprocess
import sys
import time

from rotation_rules import (
    HERE,
    PREV,
    WORK,
    PLAN,
    DAYS,
    PRODUCTS,
    YEARS,
    CU,
    HOG,
    PP,
    PRIMARY,
    AFTER,
    RULES,
    source,
    market,
    src,
    prior,
    publish,
    read,
    require,
    observe,
    decide,
    entry,
)
from rotation_paths import propose
from panel import Panel
from spread_signals import sample
from spread_collect import gather, check, part

ARCHIVE = HERE / "receipts"
STAGE = WORK / "history"
LOCK = STAGE / "history.lock"
CORE = (CU, HOG, PP, "DCE.m", "DCE.c")
GROUPS = (CORE, tuple(p for p in PRODUCTS if p not in CORE))
MAX_AGE = 25
require({p for group in GROUPS for p in group} == set(PRODUCTS) and sum(map(len, GROUPS)) == len(PRODUCTS), "PARTITION")


def windows():
    cells = []
    for y in YEARS:
        idx = [i for i, d in enumerate(DAYS) if d.startswith(str(y))]
        for j in range(4):
            lo, hi = (idx[0] + k * len(idx) // 4 for k in (j, j + 1))
            end = min(hi + MAX_AGE, idx[-1] + 1)
            require((end - lo + 4) * 111 <= 10000, "LENGTH")
            for group in GROUPS:
                cells.append((lo, hi, end, idx[-1], group))
    return cells


CELLS = windows()


class Rotation(Panel):
    def keys(self):
        # Only PP needs a second delivery. The previous main is still needed at a roll.
        m = defaultdict(set)
        for p in self.group:
            for i in range(self.lo, len(self.days)):
                if i < self.hi and self.primary(i, p):
                    for s in self.codes(i, p)[: 2 if p == PP else 1]:
                        m[p, s].add(i)
                if i > self.lo:
                    old = self.primary(i - 1, p)
                    if old and (i >= self.hi or old != self.primary(i, p)):
                        m[p, old].add(i)
                    if i >= self.hi and old != self.primary(i, p):
                        break
        return m


def create(n):
    lo, hi, end, last, group = CELLS[n]
    labels = prior.dates()[1]
    days = DAYS[:end]
    front = {d: {p: labels[p][d][0] for p in group if d in labels[p]} for d in days}
    width = {(i, p): labels[p][d][1] for i, d in enumerate(days) for p in group if d in labels[p]}
    x = Rotation(days, front, lo, hi, {last}, width)
    x.group = group
    for p in group:
        if p != PP:
            for i in range(lo, hi):
                if x.primary(i, p):
                    x.daily[p, x.codes(i, p)[1]] = {}
    return x


def allowed():
    check()
    m = PLAN["inputs"]
    require(m["sdk"] == "3.10.2" and m["seconds"] == [300, 86400] and m["use"] == ["RESEARCH", "BACKTEST"], "PROVIDER")
    require(
        m["kind"] == "CLOSED_ARCHIVE"
        and m["local_only"]
        and not any(m[k] for k in ("order_authority", "simulation_promotion", "raw_persistence", "redistribution")),
        "HISTORY_ONLY",
    )
    require(not any((path / key).exists() for path in (STAGE, WORK) for key in ("PAUSE", "BLOCKED")), "PAUSED")
    require(datetime.fromisoformat(PLAN["recorded"]) <= datetime.now(UTC), "FUTURE_PLAN")


def inputs():
    required = [
        HERE / f
        for f in ("strategy.json", "strategy.txt", "rotation_rules.py", "rotation_paths.py", "rotation_source.py")
    ]
    required += [PREV / "collection.json", source.HERE / "collection.json", source.SPECIAL / "use.json", src.RULES]
    return {str(f.relative_to(source.ROOT)): src.digest(f) for f in required}


def assemble(x, tape, pace):
    rows = []
    for i in range(x.lo, x.hi):
        day = x.days[i]
        out = {}
        for p in x.group:
            counts = x.stats[p]
            frame = sample(x, i, p)
            if isinstance(frame, str):
                counts["skip_" + frame] += 1
                out[p] = frame
                continue
            a, b, z = frame
            if p == PP:
                require(b is not None, "PP_CURVE")
            bars = x.bars[i, p, a.symbol]
            yesterday = x.days[i - 1]
            prev = x.daily[p, a.symbol][market.minute(yesterday)]
            after = [r for r in bars if 600 <= r[0] - market.minute(day) < 690]
            require([r[0] - market.minute(day) for r in after] == list(AFTER), "SESSION")
            facts = observe(p, a, b, z, prev, after, day, yesterday)
            votes = decide(p, facts)
            ordered = sorted(set(votes.values()))
            menu = [propose(x, tape, i, a, after, v, counts) for v in ordered]
            counts["ready"] += 1
            counts.update(votes.keys())
            counts["decisions"] += len(menu)
            out[p] = dict(facts=facts, events=menu)
        rows.append(dict(day=day, markets=out))
        if i % 3 == 0:
            pace.pace()
    return dict(series=rows, bounds=x.bounds(), coverage={p: x.stats[p] for p in x.group})


def worker(n):
    signal.alarm(650)
    allowed()
    require(not (HERE / "collection.json").exists() and read(STAGE / "inputs.json") == inputs(), "CHANGED_WORKER")
    x = create(n)
    pace = src.Pacer()
    with market.history(x.days[-1], "CLOSED_ARCHIVE") as api:
        tape = gather(x, api, pace)
    out = assemble(x, tape, pace)
    allowed()
    pace.pace()
    publish(part(STAGE, n), dict(index=n, **out))


def unpack(p, value):
    if isinstance(value, str):
        return None
    votes = decide(p, value["facts"])
    ordered = sorted(set(votes.values()))
    menu = value["events"]
    require(len(menu) == len(ordered), "MENU")
    return {key: menu[ordered.index(k)] for key, k in votes.items()}


def validate(n, data):
    lo, hi, end, _, group = CELLS[n]
    require(data["index"] == n and data["bounds"] == [DAYS[lo], DAYS[hi - 1], DAYS[end - 1]], "PART_BOUNDS")
    require([r["day"] for r in data["series"]] == list(DAYS[lo:hi]), "PART_DATES")
    for p in group:
        counts = Counter()
        for r in data["series"]:
            require(set(r["markets"]) == set(group), "GROUP")
            v = r["markets"][p]
            if isinstance(v, str):
                counts["skip_" + v] += 1
                continue
            counts["ready"] += 1
            choices = unpack(p, v)
            counts.update(choices.keys())
            counts["decisions"] += len(v["events"])
            reference = prior.lots(p, r["day"])[0]
            for spec, event in zip(sorted(set(decide(p, v["facts"]).values())), v["events"], strict=True):
                require(
                    spec == (event["side"], event["cut"], event["age"])
                    and event["months"] == [reference]
                    and event["products"] == [p]
                    and min(event["risk"], event["reserve"]) > 0,
                    "DECISION",
                )
                expected = {"base", "shorter", "longer", "reverse", "quarter", "delay"}
                if p == CU:
                    expected.update(("plus5", "plus10"))
                require(set(event["paths"]) == expected, "SCENARIOS")
                for name, u in event["paths"].items():
                    if isinstance(u, str):
                        require(u in ("band", "empty"), "UNPRICED")
                    else:
                        start = entry(event["cut"], int(name == "delay")) + {"plus5": 5, "plus10": 10}.get(name, 0)
                        require(
                            u["start"] == market.minute(r["day"], start)
                            and u["start"] <= u["end"]
                            and r["day"] <= u["through"] <= DAYS[end - 1],
                            "TIMING",
                        )
        tally = data["coverage"][p]
        require(
            all(tally.get(k, 0) == v for k, v in counts.items())
            and all(tally.get(k, 0) == counts[k] for k in RULES[p]),
            "COUNTS",
        )


def fetch(n):
    path = part(STAGE, n)
    info = STAGE / f"{n:02}.done.json"
    if info.exists():
        require(src.digest(path) == read(info)["digest"], "SOURCE_RECEIPT")
        validate(n, read(path))
        return
    require(not path.exists(), "ORPHAN")
    lo, hi, _, _, group = CELLS[n]
    src.log("reading", n, DAYS[lo], DAYS[hi - 1], group)
    stamp = datetime.now(UTC)
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-B", __file__, "--worker", str(n)],
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=675,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            break
        for line in result.stdout.splitlines():
            if " STOP " in line:
                src.log("worker", line)
        if "denial_or_quota True" in result.stdout:
            publish(STAGE / "BLOCKED", b"Provider access review required.\n")
            raise ValueError("DENIAL")
        require(
            attempt == 1
            and not path.exists()
            and any(q in result.stdout for q in ("Timeout", "ConnectionClosed", "ConnectionReset")),
            "WORKER_STOP",
        )
        time.sleep(8)
    finish = datetime.now(UTC)
    validate(n, read(path))
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // (1048576 if sys.platform == "darwin" else 1024)
    publish(
        info,
        dict(
            index=n,
            digest=src.digest(path),
            started=stamp.isoformat(),
            closed=finish.isoformat(),
            attempts=attempt,
            peak_mib=peak,
        ),
    )
    src.log("closed", n, "seconds", round((finish - stamp).total_seconds()), "peak_mib", peak)


def compare(old, now, p):
    """The three original controls must reproduce every aligned signal and all six execution variants."""
    old_key, key = {HOG: ("H1", "T0"), PP: ("F3", "P0"), CU: ("C5", "B0")}[p]
    if isinstance(old, str):
        require(old == now, "CHANGE_IN_INPUTS")
        return 0
    votes = unpack(p, now)
    require(votes is not None and (old_key in old["codes"]) == (key in votes), "MATCHED_RULE")
    if key not in votes:
        return 0
    current = votes[key]
    fixed = old["event"]
    require(all(current[k] == v for k, v in fixed.items() if k != "paths"), "CONTROL_TERMS")
    require(all(current["paths"][k] == v for k, v in fixed["paths"].items()), "CONTROL_EXECUTION")
    return 1


def history(year=2027, staged=False):
    require(year in (*YEARS[2:], YEARS[-1] + 1), "TRAIN_END")
    path = STAGE if staged else ARCHIVE
    rows = []
    for n in range(0, len(CELLS), 2):
        lo, _, end, _, _ = CELLS[n]
        if int(DAYS[lo][:4]) >= year:
            break
        require(int(DAYS[end - 1][:4]) < year, "TRAINING_FUTURE")
        halves = []
        for q in (n, n + 1):
            f = part(path, q)
            if staged:
                require(src.digest(f) == read(STAGE / f"{q:02}.done.json")["digest"], "NOT_CLOSED")
            data = read(f)
            validate(q, data)
            halves.append(data["series"])
        for a, b in zip(*halves, strict=True):
            require(a["day"] == b["day"], "ALIGNMENT")
            rows.append(dict(day=a["day"], markets={**a["markets"], **b["markets"]}))
    require(tuple(r["day"] for r in rows) == tuple(d for d in DAYS if int(d[:4]) < year), "TRAIN_DATES")
    return rows


def archive(verify=True):
    meta = HERE / "collection.json"
    saved = read(meta) if verify else {}
    parts = saved["parts"] if verify else [read(STAGE / f"{n:02}.done.json") for n in range(len(CELLS))]
    require(
        len(parts) == len(CELLS) and inputs() == (saved["inputs"] if verify else read(STAGE / "inputs.json")), "SOURCES"
    )
    selected = ARCHIVE if verify else STAGE
    counts = {p: Counter() for p in PRODUCTS}
    for n, item in enumerate(parts):
        f = part(selected, n)
        require(item["index"] == n and item["digest"] == src.digest(f), "PART")
        details = read(f)
        validate(n, details)
        for p, k in details["coverage"].items():
            counts[p].update(k)
    controls = Counter()
    old = read(PREV / "collection.json")
    live = history(staged=not verify)
    cursor = 0
    for n, ref in enumerate(old["parts"]):
        f = part(PREV / "receipts", n)
        require(ref["digest"] == src.digest(f), "OLD_INPUT")
        for r in read(f)["series"]:
            require(live[cursor]["day"] == r["day"], "SAME_SESSION")
            for p in PRIMARY:
                controls[p] += compare(r["markets"][p], live[cursor]["markets"][p], p)
            cursor += 1
    require(cursor == len(DAYS) and controls == {CU: 90, HOG: 191, PP: 136}, "REFERENCE")
    old = read(source.HERE / "collection.json")["coverage"]
    for p in PRODUCTS:
        for k in ("days", "bars", "5m", "empty", "empty_5m"):
            for tag in ("main", "later") if p == PP else ("main",):
                key = tag + "_" + k
                require(counts[p][key] == old[p].get(key, 0), "COVERAGE")
        require(counts[p]["ready"] == old[p]["ready"], "ELIGIBILITY")
    if not verify:
        for n in range(len(CELLS)):
            publish(part(ARCHIVE, n), part(STAGE, n).read_bytes())
    publish(meta, dict(inputs=inputs(), parts=parts, coverage=counts, controls=controls), verify)
    src.log("reconciled", len(live), "days", sum(controls.values()), "control triggers")


def collect(through):
    if (HERE / "collection.json").exists():
        return archive()
    STAGE.mkdir(exist_ok=True, parents=True)
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        allowed()
        publish(STAGE / "inputs.json", inputs())
        for n in range(through):
            allowed()
            if n >= 16 and n % 8 == 0:
                require((HERE / "decisions" / (DAYS[CELLS[n][0]][:4] + ".json.gz")).exists(), "PRIOR_DECISION")
            fetch(n)
        if through == len(CELLS):
            archive(False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true")
    g.add_argument("--collect-through", type=int, choices=range(1, len(CELLS) + 1))
    g.add_argument("--worker", type=int, choices=range(len(CELLS)))
    args = parser.parse_args()
    if args.check:
        archive()
    elif args.worker is not None:
        src.scoped(lambda: worker(args.worker))
    else:
        src.scoped(lambda: collect(args.collect_through))
