"""Entry states and matched exits. Only derived records leave the worker."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
import argparse
import fcntl
import resource
import signal
import subprocess
import sys
import time

from hp_rules import (
    HERE,
    PREV,
    PLAN,
    DAYS,
    GROUP,
    EXITS,
    CU,
    CF,
    PP,
    RUNTIME,
    require,
    read,
    publish,
    src,
    source as s,
    intent,
    cotton_flags,
    requested,
    previous,
)
from hp_paths import execute, setup
import reg_collect as parent
from protect_source import market, part
from next_breaks import signals as copper_proposals
import five_source

STAGE = RUNTIME / "history"
SAVED = HERE / "receipts"
INDEX = HERE / "collection.json"
BATCHES = parent.BATCHES
require(len(BATCHES) == 24 and GROUP == tuple(PLAN["products"]), "EXTENT")
RULES = ("strategy.txt", "strategy.json", "hp_rules.py", "hp_paths.py", "hp_collect.py")


def provenance():
    files = [HERE / k for k in RULES]
    files += [PREV / k for k in ("collection.json", "reg_rules.py", "reg_collect.py", "reg_paths.py")]
    files += [
        parent.old.HERE / "next_breaks.py",
        parent.old.PREV / "solo_paths.py",
        s.INDEX,
        s.HERE / "protect_paths.py",
        s.source.SPECIAL / "use.json",
        src.RULES,
    ]
    return {str(f.relative_to(s.ROOT)): src.digest(f) for f in files}


def allowed():
    parent.allowed()
    require(not any((d / k).exists() for d in (RUNTIME, STAGE) for k in ("PAUSE", "BLOCKED")), "PAUSED")
    require(
        PLAN["inputs"]["sdk"] == previous.PLAN["inputs"]["sdk"]
        and PLAN["inputs"]["kind"] == "CLOSED_ARCHIVE"
        and datetime.fromisoformat(PLAN["recorded"]) <= datetime.now(UTC),
        "USE",
    )


def original(n):
    path = part(parent.SAVED, n)
    require(src.digest(path) == read(parent.INDEX)["parts"][n]["digest"], "PREVIOUS")
    return read(path)


def event(x, tape, i, a, side):
    spec = EXITS[a.p]
    entry, friction = setup(a, side, spec)
    require(a.am[-1][0] + 15 == market.minute(DAYS[i], 600), "HOUR")
    trials = {}
    traces = {}
    for mode in requested(a.p):
        paths, log = execute(x, tape, i, entry, spec["age"], mode)
        trials[mode] = paths
        if log:
            traces[mode] = log
    return dict(
        side=side,
        month=a.symbol,
        cut=600,
        distance=entry.distance * a.mult,
        risk=entry.risk,
        reserve=entry.reserve,
        friction=friction,
        paths=trials,
        logs=traces,
    )


def assemble(n, x, tape, pace):
    # Independent replay of the previous archive, including the legacy FL, CA and SA controls.
    prior = original(n)
    mirror = parent.assemble(n, x, tape, pace)
    require(mirror["series"] == prior["series"], "DECISION_HISTORY")
    anchors = copper_proposals(n)
    rows = []
    for i, day in enumerate(DAYS[x.lo : x.hi], x.lo):
        additions = {}
        for p in GROUP:
            frame = mirror["series"][i - x.lo]["markets"][p]
            if isinstance(frame, str):
                continue
            a = s.sample(x, i, p)[0]
            extra = {}
            if p == CF:
                h = [x.daily[p, a.symbol][market.minute(d)] for d in DAYS[i - 61 : i]]
                extra = cotton_flags(h, a.am)
            if p == CU:
                extra = dict(side=anchors[i]["side"] if i in anchors else 0)
            names = intent(p, frame["z"], extra)
            order = event(x, tape, i, a, extra["side"] if p == CU else (-1 if p == CF else 1)) if names else None
            additions[p] = dict(flags=extra, raw=names, event=order)
        rows.append(dict(day=day, markets=additions))
        if i % 3 == 0:
            pace.pace()
    return dict(
        series=rows,
        bounds=list(x.bounds()),
        coverage={p: {k: v for k, v in x.stats[p].items() if not k.startswith(("PL", "CS"))} for p in GROUP},
    )


def check_path(e, mode, p, i):
    paths = e["paths"][mode]
    names = {"base", "plus5", "plus10", "delay", "quarter", "shorter", "longer", "reverse"}
    require(set(paths) == names | ({"through"} if p == PP else set()), "TIMINGS")
    for key, u in paths.items():
        if isinstance(u, str):
            require(u in ("band", "empty"), "NO_FILL")
            continue
        start = market.minute(DAYS[i], 630 + {"plus5": 5, "plus10": 10, "delay": 15}.get(key, 0))
        age = EXITS[p]["age"]
        end = {"shorter": 3 * age // 4, "longer": 5 * age // 4}.get(key, age)
        require(
            start == u["start"] <= u["end"]
            and u["through"] == DAYS[i + len(u["marks"]) - 1]
            and u["through"][:4] == DAYS[i][:4]
            and len(u["marks"]) <= end + 1
            and u["margin"] > 0,
            "CLOCK",
        )
        if mode == "daycap":
            require(u["through"] == DAYS[i], "FLAT")
        if key == "base":
            require(
                len(u["carry"]) + 1 == len(u["trace"]) == len(u["marks"]) and u["trace"][-1][-1] == u["end"], "TRACE"
            )
            if mode in e["logs"]:
                log = e["logs"][mode]
                level = -e["distance"]
                for when, _, prev, nxt, _, _ in log["updates"]:
                    require(u["start"] < when <= u["end"] and level == prev < nxt, "RATCHET")
                    level = nxt
                require(
                    level == log["stop"] and all(u["start"] < v[0] <= u["end"] for v in log["decisions"]), "PROTECTED"
                )


def validate(n, doc):
    lo, hi, end, _ = BATCHES[n]
    prior = original(n)
    anchors = copper_proposals(n)
    require(
        doc["index"] == n
        and doc["bounds"] == [DAYS[lo], DAYS[hi - 1], DAYS[end - 1]]
        and len(doc["series"]) == hi - lo,
        "DATES",
    )
    totals = Counter()
    for p in GROUP:
        before = prior["coverage"][p]
        current = doc["coverage"][p]
        require(
            current == {k: v for k, v in before.items() if not k.startswith(("PL", "CS"))}
            and current["main_days"] == hi - lo
            and current["main_bars"] * 3 == current["main_5m"]
            and not current["main_empty_5m"]
            and not current["main_empty"],
            "MARKET",
        )
        totals[p] = current.get("control", 0)
        for i, (row, old) in enumerate(zip(doc["series"], prior["series"], strict=True), lo):
            require(row["day"] == old["day"] == DAYS[i], "DAY")
            earlier = old["markets"][p]
            if isinstance(earlier, str):
                require(p not in row["markets"], "SKIP")
                continue
            v = row["markets"][p]
            if p == CU:
                require(v["flags"]["side"] == (anchors[i]["side"] if i in anchors else 0), "DIRECTION")
            names = intent(p, earlier["z"], v["flags"])
            e = v["event"]
            require(names == v["raw"] and bool(names) == bool(e), "VOTE")
            if not names:
                continue
            require(
                e["side"] == (v["flags"]["side"] if p == CU else -1 if p == CF else 1)
                and e["risk"] == e["distance"] + e["friction"]
                and e["risk"] > e["friction"] > 0
                and e["reserve"] > 0
                and e["cut"] == 600
                and e["month"] == five_source.prior.dates()[1][p][DAYS[i]][0]
                and set(e["paths"]) == set(requested(p)),
                "ENTRY",
            )
            totals.update(names)
            for root in ("CS5", "CS6", "PL3", "PL5", "C05"):
                if root in names:
                    ref = anchors[i] if p == CU else earlier["events"][root]
                    mode = {CF: "hold", PP: "cap", CU: "lock.none"}[p]
                    require(
                        all(ref[f] == e[f] for f in ("side", "month", "cut", "friction", "reserve", "risk", "distance"))
                        and ref["paths"] == e["paths"][mode],
                        "SAME_" + root,
                    )
                    if p == CF:
                        require(ref["paired"] == e["paths"]["failure"], "SAME_EXIT")
            for mode in requested(p):
                check_path(e, mode, p, i)
                for case, u in e["paths"][mode].items():
                    original_path = e["paths"][requested(p)[0]][case]
                    require(
                        u == original_path
                        if isinstance(u, str)
                        else isinstance(original_path, dict) and original_path["start"] == u["start"],
                        "SAME_ENTRY",
                    )
    return totals


def worker(n):
    signal.alarm(650)
    allowed()
    require(not INDEX.exists() and provenance() == read(STAGE / "inputs.json"), "LOCKED")
    x = s.create(n)
    x.group = GROUP
    pace = src.Pacer()
    with market.history(x.days[-1], "CLOSED_ARCHIVE") as api:
        tape = s.gather(x, api, pace)
    doc = assemble(n, x, tape, pace)
    allowed()
    pace.pace()
    batch = dict(index=n, **doc)
    validate(n, batch)
    publish(part(STAGE, n), batch)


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
        sum(matches[p] for p in GROUP),
    )


def archive(verify=True):
    meta = (
        read(INDEX)
        if verify
        else dict(
            inputs=read(STAGE / "inputs.json"), parts=[read(STAGE / f"{n:02}.done.json") for n in range(len(BATCHES))]
        )
    )
    require(len(meta["parts"]) == 24 and provenance() == meta["inputs"], "INPUT")
    counts = {p: Counter() for p in GROUP}
    matched = Counter()
    path = SAVED if verify else STAGE
    for n, item in enumerate(meta["parts"]):
        f = part(path, n)
        doc = read(f)
        result = validate(n, doc)
        require(item["index"] == n and src.digest(f) == item["digest"] and result == item["matched"], "CHECK_PART")
        matched.update(result)
        for p, coverage in doc["coverage"].items():
            counts[p].update(coverage)
    require(
        counts[CU]["C05"] == matched["C05"] == 55
        and all(
            matched[k] == read(parent.INDEX)["coverage"][p][k]
            for p, k in ((CF, "CS5"), (CF, "CS6"), (PP, "PL3"), (PP, "PL5"))
        )
        and all(
            counts[p]["main_days"] == len(DAYS) and matched[p] == read(parent.INDEX)["controls"][p] > 0 for p in GROUP
        ),
        "CONTROLS",
    )
    if not verify:
        for n in range(len(BATCHES)):
            publish(part(SAVED, n), part(path, n).read_bytes())
    publish(INDEX, dict(parts=meta["parts"], inputs=provenance(), coverage=counts, controls=matched), verify)
    src.log("Verified", len(DAYS), "trading dates and", sum(matched[p] for p in GROUP), "controls")
    return counts


def collect(limit):
    if INDEX.exists():
        return archive()
    require(limit <= 16 or (HERE / "nominations.json").is_file(), "PRESCREEN_FIRST")
    STAGE.mkdir(parents=True, exist_ok=True)
    with (STAGE / "history.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        allowed()
        publish(STAGE / "inputs.json", provenance())
        for n in range(limit):
            allowed()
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
