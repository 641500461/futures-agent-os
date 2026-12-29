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

from reg_rules import (
    HERE,
    PREV,
    PLAN,
    DAYS,
    GROUP,
    EXITS,
    CONTROL,
    SLOTS,
    SPECS,
    PP,
    CU,
    CF,
    RUNTIME,
    require,
    read,
    publish,
    src,
    source as s,
    vote,
    features,
)
import next_collect as old
from protect_source import market, part
import five_source
from reg_paths import setup, price
import slow_collect as earlier

STAGE = RUNTIME / "history"
SAVED = HERE / "receipts"
INDEX = HERE / "collection.json"
BATCHES = old.BATCHES
require(len(BATCHES) == 24 and BATCHES == s.BATCHES and GROUP == old.GROUP, "EXTENT")


def cotton(n):
    path = part(earlier.SAVED, n)
    require(src.digest(path) == read(earlier.INDEX)["parts"][n]["digest"], "WEEK_SOURCE")
    return read(path)["series"]


def provenance():
    files = [HERE / k for k in ("strategy.txt", "strategy.json", "reg_rules.py", "reg_collect.py", "reg_paths.py")]
    files += [
        PREV / "collection.json",
        PREV / "slow_rules.py",
        old.HERE / "next_collect.py",
        old.HERE / "collection.json",
        old.anchor.INDEX,
        old.PREV / "solo_paths.py",
        s.INDEX,
        s.HERE / "protect_source.py",
        s.HERE / "protect_paths.py",
        s.source.SPECIAL / "use.json",
        src.RULES,
    ]
    return {str(f.relative_to(s.ROOT)): src.digest(f) for f in files}


def allowed():
    old.allowed()
    require(not any((d / k).exists() for d in (RUNTIME, STAGE) for k in ("PAUSE", "BLOCKED")), "PAUSED")
    require(
        PLAN["inputs"]["seconds"] == [300, 86400]
        and PLAN["inputs"]["kind"] == "CLOSED_ARCHIVE"
        and PLAN["inputs"]["sdk"] == s.PLAN["inputs"]["sdk"]
        and datetime.fromisoformat(PLAN["recorded"]) <= datetime.now(UTC),
        "USE",
    )


def proposal(x, tape, i, a, k, side):
    spec = EXITS[SPECS[k]["style"]]
    entry, friction = setup(a, side, spec)
    require(a.p == SPECS[k]["p"] and a.am[-1][0] + 15 == market.minute(DAYS[i], 600), "DECISION")
    order = dict(
        side=side,
        month=a.symbol,
        cut=600,
        distance=entry.distance * a.mult,
        risk=entry.risk,
        reserve=entry.reserve,
        friction=friction,
    )
    order["paths"] = price(x, tape, i, entry, spec["age"], 630, spec["kind"])
    order["paired"] = price(x, tape, i, entry, spec["age"], 630, "failure" if a.p == CF else "first")
    return order


def assemble(n, x, tape, pace):
    frames = old.controls(n)["series"]
    seq = s.relative(int(DAYS[x.lo][:4]))
    rows = []
    copper = old.reference(n)
    week = cotton(n)
    for i in range(x.lo, x.hi):
        day = DAYS[i]
        out = {}
        baseline = frames[i - x.lo]
        require(baseline["day"] == day, "DAY")
        for p in GROUP:
            control = baseline["markets"][p]
            stats = x.stats[p]
            frame = s.sample(x, i, p)
            if isinstance(frame, str):
                require(frame == control, "UNAVAILABLE")
                out[p] = frame
                stats["skip_" + frame] += 1
                continue
            a, b, z = frame
            raw = x.bars[i, p, a.symbol]
            base = market.minute(day)
            h = [x.daily[p, a.symbol][market.minute(d)] for d in DAYS[i - 61 : i]]
            # Independent reconciliation only. The new feature function never sees post-10:00 bars.
            post = [v for v in raw if 600 <= v[0] - base < 690]
            facts = s.old.observe(p, a, b, z, h[-1], post, day, DAYS[i - 1])
            extra = s.augment(p, a, h, z, seq, i)
            require(
                isinstance(control, dict) and control["facts"] == facts and control["extra"] == extra, "DECISION_FACTS"
            )
            intent = s.decide(p, facts, extra).get(CONTROL[p])
            if intent:
                require(s.propose(x, tape, i, a, post, intent, extra) == s.unpack(p, control)[CONTROL[p]], "ORIGINAL")
                stats["control"] += 1
            night = [v for v in raw if v[0] < base + 540]
            prev = x.prior_bars[i, p, a.symbol][:4]
            far = [x.daily[p, x.codes(i, p)[1]][market.minute(d)] for d in DAYS[i - 6 : i]] if p == PP else []
            reference = week[i - x.lo]["markets"][CF] if p == CF else None
            obj = features(p, a, h, i, night, prev, far, reference["z"]["week"] if p == CF else None)
            if p == CU:
                c05 = copper[i - x.lo]["markets"][p]["events"].get("C05")
                confirm = old.features(a, b, h, facts["week"], prev, night, "A", list(a.am), [])
                require(confirm["c05"] == (c05["side"] if c05 else 0), "SIDE")
                if c05:
                    require(old.original_paths.proposal(x, tape, i, a, a.am, "C05", c05["side"]) == c05, "C05")
                    stats["C05"] += 1
                events = {}
            else:
                choices = vote(p, obj)
                if p == CF:
                    test = reference["events"].get("S1", {}).get("side", 0)
                    require(("CS1" in choices) == (test == -1), "MIRROR")
                # Identical raw orders share a replay, never account state.
                cache = {}
                events = {}
                for k, side in choices.items():
                    style = SPECS[k]["style"]
                    if style not in cache:
                        cache[style] = proposal(x, tape, i, a, k, side)
                    events[k] = cache[style]
            out[p] = dict(z=obj, events=events)
            stats.update(events.keys())
            stats["ready"] += 1
        rows.append(dict(day=day, markets=out))
        if not i % 3:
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
    original = old.controls(n)
    require(
        doc["index"] == n
        and doc["bounds"] == [DAYS[lo], DAYS[hi - 1], DAYS[end - 1]]
        and len(doc["series"]) == hi - lo,
        "BOUNDS",
    )
    matched = Counter()
    ref_cu = old.reference(n)
    ref_cf = cotton(n)
    for p in GROUP:
        counts = Counter()
        for i, (r, ref) in enumerate(zip(doc["series"], original["series"], strict=True), lo):
            require(
                r["day"] == ref["day"] == DAYS[i] and set(r["markets"]) == set(GROUP) and set(r) == {"day", "markets"},
                "ALIGN",
            )
            e, prev = r["markets"][p], ref["markets"][p]
            if isinstance(prev, str):
                require(e == prev, "REASONS")
                counts["skip_" + e] += 1
                continue
            require(set(e) == {"z", "events"}, "VOTE_FIELDS")
            counts["ready"] += 1
            if s.unpack(p, prev).get(CONTROL[p]):
                matched[p] += 1
                counts["control"] += 1
            if p == CU:
                v = e["z"]
                rank = v["rank"]
                require(
                    not e["events"]
                    and 0 <= rank <= 46
                    and v["level"] == int(rank > 30) - int(rank <= 15)
                    and v["expansion"] in (-1, 0, 1),
                    "REGIME",
                )
                counts["C05"] += int("C05" in ref_cu[i - lo]["markets"][p]["events"])
                continue
            if p == CF:
                reference = ref_cf[i - lo]["markets"][p]
                require(
                    e["z"]["week"] == reference["z"]["week"]
                    and ("CS1" in e["events"]) == (reference["events"].get("S1", {}).get("side") == -1),
                    "WEEK",
                )
            votes = vote(p, e["z"])
            require(votes.keys() == e["events"].keys(), "VOTES")
            for k, side in votes.items():
                event = e["events"][k]
                require(
                    event["side"] == side
                    and side == (-1 if p == CF else 1)
                    and event["risk"] == event["friction"] + event["distance"]
                    and 0 < event["friction"] < event["risk"]
                    and event["month"] == five_source.prior.dates()[1][p][DAYS[i]][0]
                    and event["reserve"] > 0
                    and event["cut"] == 600,
                    "ORDER",
                )
                for field in ("paths", "paired"):
                    paths = event[field]
                    check_path(paths, i, k)
                    horizon = EXITS[SPECS[k]["style"]]["age"]
                    for key, u in paths.items():
                        if isinstance(u, dict):
                            age = {"shorter": 3 * horizon // 4, "longer": 5 * horizon // 4}.get(key, horizon)
                            require(
                                len(u["marks"]) <= age + 1
                                and u["reason"]
                                in (
                                    {"roll", "cut", "stop", "time"}
                                    | ({"target"} if p == PP else {"invalid"} if field == "paired" else set())
                                ),
                                "AGE",
                            )
                        if field == "paired":
                            other = event["paths"][key]
                            if isinstance(u, str):
                                require(other == u, "SAME_BAND")
                            else:
                                require(
                                    u["start"] == other["start"]
                                    and u["end"] <= other["end"]
                                    and u["marks"][:-1] == other["marks"][: len(u["marks"]) - 1],
                                    "PAIRED_PREFIX",
                                )
                counts[k] += 1
        reported = doc["coverage"][p]
        require(
            all(counts[v] == reported.get(v, 0) for v in (*counts.keys(), *SPECS))
            and reported["main_days"] == hi - lo
            and reported["main_bars"] * 3 == reported["main_5m"]
            and not reported["main_empty"]
            and not reported["main_empty_5m"],
            "COVERAGE",
        )
    return matched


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
        counts[CU]["C05"] == 55
        and all(
            counts[p]["main_days"] == len(DAYS) and matched[p] == read(s.INDEX)["coverage"][p][CONTROL[p]] > 0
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
