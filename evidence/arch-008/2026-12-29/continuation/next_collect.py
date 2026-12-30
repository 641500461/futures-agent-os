"""Serial archived K-line research. Persist decisions and cash paths only, never a raw series."""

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
from next_rules import (
    PLAN,
    HERE,
    DAYS,
    CONTROL,
    GROUP,
    EXITS,
    PP,
    CU,
    PREV,
    CLOCKS,
    SPECS,
    SLOTS,
    RUNTIME,
    require,
    src,
    source as s,
    read,
    publish,
    vote,
    features,
)
from next_paths import proposal
import solo_collect as anchor
import solo_paths as original_paths
from protect_source import BATCHES, part, market

STAGE = RUNTIME / "history"
SAVED = HERE / "receipts"
INDEX = HERE / "collection.json"


def provenance():
    files = [HERE / k for k in ("strategy.txt", "strategy.json", "next_rules.py", "next_paths.py", "next_collect.py")]
    files += [
        PREV / "collection.json",
        PREV / "solo_rules.py",
        PREV / "solo_paths.py",
        PREV / "solo_collect.py",
        s.INDEX,
        s.HERE / "protect_source.py",
        s.HERE / "protect_paths.py",
        s.source.SPECIAL / "use.json",
        src.RULES,
    ]
    return {str(f.relative_to(s.ROOT)): src.digest(f) for f in files}


def allowed():
    anchor.allowed()
    require(not any((d / k).exists() for d in (RUNTIME, STAGE) for k in ("PAUSE", "BLOCKED")), "PAUSED")
    require(
        PLAN["inputs"]["seconds"] == [300, 86400]
        and PLAN["inputs"]["kind"] == "CLOSED_ARCHIVE"
        and PLAN["inputs"]["sdk"] == s.PLAN["inputs"]["sdk"]
        and datetime.fromisoformat(PLAN["recorded"]) <= datetime.now(UTC),
        "USE",
    )


def controls(n):
    f = part(s.SAVED, n)
    require(src.digest(f) == read(s.INDEX)["parts"][n]["digest"], "SOURCE_LOCK")
    return read(f)


def reference(n):
    f = part(anchor.SAVED, n)
    require(src.digest(f) == read(anchor.INDEX)["parts"][n]["digest"], "ARCHIVE")
    return read(f)["series"]


def assemble(n, x, tape, pace):
    baseline = reference(n)
    original = controls(n)["series"]
    seq = s.relative(int(DAYS[x.lo][:4]))
    rows = []
    for i in range(x.lo, x.hi):
        day = DAYS[i]
        out = {}
        row = original[i - x.lo]
        require(row["day"] == day, "DAY")
        for p in GROUP:
            old = row["markets"][p]
            stats = x.stats[p]
            frame = s.sample(x, i, p)
            if isinstance(frame, str):
                require(frame == old, "UNAVAILABLE")
                out[p] = frame
                stats["skip_" + frame] += 1
                continue
            a, b, z = frame
            h = [x.daily[p, a.symbol][market.minute(d)] for d in DAYS[i - 61 : i]]
            post = [v for v in x.bars[i, p, a.symbol] if 600 <= v[0] - market.minute(day) < 690]
            require([v[0] - market.minute(day) for v in post] == list(s.old.AFTER), "POST")
            facts = s.old.observe(p, a, b, z, h[-1], post, day, DAYS[i - 1])
            extra = s.augment(p, a, h, z, seq, i)
            require(isinstance(old, dict) and old["facts"] == facts and old["extra"] == extra, "DECISION_FACTS")
            intent = s.decide(p, facts, extra).get(CONTROL[p])
            events = {}
            if intent:
                control = s.propose(x, tape, i, a, post, intent, extra)
                require(control == s.unpack(p, old)[CONTROL[p]], "SAME_TRADE")
                stats["control"] += 1
            base = market.minute(day)
            raw = x.bars[i, p, a.symbol]
            night = [v for v in raw if v[0] < base + 540]
            yesterday = x.prior_bars[i, p, a.symbol]
            before = baseline[i - x.lo]["markets"][p]
            require(p != PP or b is not None, "CURVE")
            slots = {}
            far_raw = x.bars[i, p, b.symbol] if p == PP else ()
            for slot in CLOCKS[p]:
                cut = SLOTS[slot][0]
                prefix = [v for v in raw if base + 540 <= v[0] < base + cut]
                far = [v for v in far_raw if base + 540 <= v[0] < base + cut]
                obj = features(a, b, h, facts["week"], yesterday[: len(prefix)], night, slot, prefix, far)
                if p == CU:
                    c05 = before["events"].get("C05")
                    require(obj["c05"] == (c05["side"] if c05 else 0), "OLD_VOTE")
                    if c05:
                        check = original_paths.proposal(x, tape, i, a, prefix, "C05", obj["c05"])
                        require(check == c05, "OLD_C05")
                        stats["reproduced"] += 1
                slots[slot] = obj
                for k, side in vote(p, slot, obj).items():
                    entry = proposal(x, tape, i, a, prefix, k, side)
                    if p == CU and SPECS[k]["style"] == "trend":
                        require(entry == c05, "CONTROL_C05")
                    events[k] = entry
            out[p] = dict(slots=slots, events=events)
            stats.update(events.keys())
            stats["ready"] += 1
        rows.append(dict(day=day, markets=out))
        if i % 3 == 0:
            pace.pace()
    return dict(series=rows, bounds=list(x.bounds()), coverage={p: x.stats[p] for p in GROUP})


def check_path(paths, i, k):
    rule = SPECS[k]
    through = {"through"} if EXITS[rule["style"]]["kind"] == "cap" else set()
    require(
        set(paths) == {"base", "plus5", "plus10", "quarter", "shorter", "longer", "delay", "reverse"} | through,
        "PATH_SET",
    )
    for case, u in paths.items():
        if isinstance(u, str):
            require(u in ("empty", "band"), "EXIT")
            continue
        require(
            u["start"]
            == market.minute(DAYS[i], SLOTS[rule["slot"]][1] + {"plus5": 5, "plus10": 10, "delay": 15}.get(case, 0))
            <= u["end"]
            and DAYS[i + len(u["marks"]) - 1] == u["through"]
            and u["through"][:4] == DAYS[i][:4]
            and u["margin"] > 0,
            "PATH_DATES",
        )
        if case == "base":
            require(
                len(u["trace"]) == len(u["marks"]) == 1 + len(u["carry"]) and u["trace"][-1][-1] == u["end"], "TRACE"
            )


def validate(n, doc):
    lo, hi, end, _ = BATCHES[n]
    original = controls(n)
    history = reference(n)
    require(
        doc["index"] == n
        and doc["bounds"] == [DAYS[lo], DAYS[hi - 1], DAYS[end - 1]]
        and len(doc["series"]) == hi - lo,
        "BOUNDS",
    )
    matched = Counter()
    for p in GROUP:
        counts = Counter()
        for i, (r, ref) in enumerate(zip(doc["series"], original["series"], strict=True), lo):
            require(r["day"] == ref["day"] == DAYS[i] and set(r["markets"]) == set(GROUP), "ALIGN")
            require(set(r) == {"day", "markets"}, "DERIVED_DAY")
            e, prev = r["markets"][p], ref["markets"][p]
            if isinstance(prev, str):
                require(e == prev, "REASONS")
                counts["skip_" + e] += 1
                continue
            control = s.unpack(p, prev).get(CONTROL[p])
            counts["ready"] += 1
            if control:
                matched[p] += 1
                counts["control"] += 1
            require(set(e) == {"events", "slots"} and set(e["slots"]) == set(CLOCKS[p]), "DERIVED_TERMS")
            votes = {}
            base = history[i - lo]["markets"][p]
            if p == CU:
                c05 = base["events"].get("C05")
                require(e["slots"]["A"]["c05"] == (c05["side"] if c05 else 0), "ARCHIVED_C05")
                counts["reproduced"] += int(bool(c05))
            for slot in CLOCKS[p]:
                z = e["slots"][slot]
                require(
                    z["week"] == prev["facts"]["week"]
                    and z["trend"] == prev["facts"]["move20"]
                    and all(v in (-1, 0, 1) for v in z.values()),
                    "RECONCILE",
                )
                votes.update(vote(p, slot, z))
            require(set(votes) == set(e["events"]), "VOTES")
            for k, side in votes.items():
                event = e["events"][k]
                require(
                    set(event) == {"side", "month", "cut", "distance", "risk", "reserve", "friction", "paths"}
                    and event["side"] == side
                    and event["cut"] == SLOTS[SPECS[k]["slot"]][0]
                    and event["risk"] == event["distance"] + event["friction"]
                    and event["reserve"] > event["risk"] > 0,
                    "TERMS",
                )
                check_path(event["paths"], i, k)
                if p == CU:
                    require(
                        event["risk"] == c05["risk"]
                        and event["reserve"] == c05["reserve"]
                        and event["month"] == c05["month"],
                        "SAME_CU",
                    )
                    if SPECS[k]["style"] == "trend":
                        require(event == c05, "SAME_PATH")
                    for case, u in event["paths"].items():
                        v = c05["paths"][case]
                        if isinstance(v, str):
                            require(u == v, "FILL_STATE")
                        else:
                            require(u["start"] == v["start"], "SAME_OPEN")
                elif p == PP:
                    require(side == 1, "LONG_ONLY")
                else:
                    require(
                        all(isinstance(v, str) or len(v["marks"]) == 1 for v in event["paths"].values()), "INTRADAY"
                    )
            counts.update(votes.keys())
        reported = doc["coverage"][p]
        previous = original["coverage"][p]
        require(
            all(
                reported.get(k, 0) == previous.get(k, 0)
                for k in ("main_days", "main_5m", "main_bars", "main_empty", "main_empty_5m", "contracts", "ready")
            )
            and reported["main_days"] == hi - lo
            and reported["main_bars"] * 3 == reported["main_5m"]
            and not reported["main_empty"]
            and not reported["main_empty_5m"]
            and counts["control"] == previous.get(CONTROL[p], 0),
            "COVERAGE",
        )
        require(all(reported.get(k, 0) == v for k, v in counts.items()), "COUNTS")
    return dict(matched)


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
        sum(matches.values()),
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
        all(
            counts[p]["main_days"] == len(DAYS) and matched[p] == read(s.INDEX)["coverage"][p][CONTROL[p]] > 0
            for p in GROUP
        ),
        "CONTROLS",
    )
    require(counts[CU]["reproduced"] == read(anchor.INDEX)["coverage"][CU]["C05"], "C05_COUNT")
    if not verify:
        for n in range(len(BATCHES)):
            publish(part(SAVED, n), part(path, n).read_bytes())
    publish(INDEX, dict(parts=meta["parts"], inputs=provenance(), coverage=counts, controls=matched), verify)
    src.log("Verified", len(DAYS), "trading dates and", sum(matched.values()), "controls")
    return counts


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
