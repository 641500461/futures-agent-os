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
from comp_rules import (
    PLAN,
    HERE,
    DAYS,
    CORE,
    GROUP,
    EXITS,
    CU,
    RUNTIME,
    require,
    src,
    source as s,
    read,
    publish,
    afternoon,
    lunch,
    admissible,
)
from comp_paths import copper, afternoon_trade
from protect_source import BATCHES, part, market

STAGE = RUNTIME / "history"
SAVED = HERE / "receipts"
INDEX = HERE / "collection.json"


def provenance():
    files = [HERE / k for k in ("strategy.txt", "strategy.json", "comp_rules.py", "comp_paths.py", "comp_collect.py")]
    files += [
        s.INDEX,
        s.HERE / "protect_source.py",
        s.HERE / "protect_paths.py",
        s.source.SPECIAL / "use.json",
        src.RULES,
    ]
    return {str(f.relative_to(s.ROOT)): src.digest(f) for f in files}


def allowed():
    s.allowed()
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


def assemble(n, x, tape, pace):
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
            intent = s.decide(p, facts, extra).get(CORE[p])
            events = {}
            if intent:
                control = s.propose(x, tape, i, a, post, intent, extra)
                require(control == s.unpack(p, old)[CORE[p]], "SAME_TRADE")
                stats["control"] += 1
                if p == CU:
                    events = copper(x, tape, i, a, post, intent, extra, control)
            if p != CU:
                z = lunch(p, a, h[-1], post, facts, extra)
                for k, side in afternoon(p, z).items():
                    e = afternoon_trade(x, tape, i, a, post, k, side)
                    events[k] = e
                    stats["eligible_" + k] += int(admissible(k, e["risk"]))
                out[p] = dict(terms=z, events=events)
            else:
                out[p] = events
            stats.update(events.keys())
            stats["ready"] += 1
        rows.append(dict(day=day, markets=out))
        if i % 3 == 0:
            pace.pace()
    return dict(series=rows, bounds=x.bounds(), coverage={p: x.stats[p] for p in GROUP})


def check_path(paths, i):
    require(set(paths) == {"base", "plus5", "plus10", "quarter", "shorter", "longer", "delay", "reverse"}, "PATH_SET")
    for case, u in paths.items():
        if isinstance(u, str):
            require(u in ("empty", "band"), "EXIT")
            continue
        require(
            u["start"] <= u["end"]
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
            e, prev = r["markets"][p], ref["markets"][p]
            if isinstance(prev, str):
                require(e == prev, "REASONS")
                counts["skip_" + e] += 1
                continue
            control = s.unpack(p, prev).get(CORE[p])
            counts["ready"] += 1
            if control:
                matched[p] += 1
                counts["control"] += 1
            if p == CU:
                require(set(e) == (set(EXITS) - {"CA"} if control else set()), "OVERNIGHT")
                counts.update(e.keys())
                for paths in e.values():
                    check_path(paths, i)
                    for case, path in paths.items():
                        old = control["paths"][case]
                        if isinstance(old, str):
                            require(path == old, "CU_FILL")
                        else:
                            require(
                                path["start"] == old["start"] and path["costs"][0][0] == old["costs"][0][0], "CU_ENTRY"
                            )
                continue
            terms = e["terms"]
            require(
                terms["week"] == prev["facts"]["week"]
                and terms["trend"] == prev["facts"]["move20"]
                and terms["residual"] == prev["extra"]["residual"],
                "AGREE",
            )
            votes = afternoon(p, terms)
            require(set(votes) == set(e["events"]), "VOTES")
            for k, side in votes.items():
                event = e["events"][k]
                require(
                    event["side"] == side
                    and event["cut"] == 810
                    and event["risk"] == event["distance"] + event["friction"]
                    and event["reserve"] > event["risk"] > 0,
                    "TERMS",
                )
                check_path(event["paths"], i)
                counts["eligible_" + k] += int(admissible(k, event["risk"]))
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
            and counts["control"] == previous.get(CORE[p], 0),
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
            counts[p]["main_days"] == len(DAYS) and matched[p] == read(s.INDEX)["coverage"][p][CORE[p]] > 0
            for p in GROUP
        ),
        "CONTROLS",
    )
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
