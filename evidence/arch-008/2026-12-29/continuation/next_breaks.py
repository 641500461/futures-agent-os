"""Diagnostic 5-minute discontinuities for C05 only; no raw bars leave the reader."""

from __future__ import annotations

from copy import copy
from datetime import date, datetime, UTC, timedelta
import argparse
import fcntl
import resource
import signal
import subprocess
import sys
import time
from next_rules import HERE, PREV, RUNTIME, CU, DAYS, read, publish, require, src, source as s
import next_collect as parent
from next_collect import reference, original_paths, BATCHES, part, market

STAGE = RUNTIME / "breaks"
INDEX = HERE / "breaks.json.gz"
CODES = ("H", "F", "B")
POLICY = read(HERE / "break-plan.json")
require(
    POLICY["basis"] == "C05 only" and not any(POLICY[k] for k in ("affects_gate", "new_nominations", "weekly_change")),
    "DIAGNOSTIC",
)


def skip(day, following):
    a, b = map(date.fromisoformat, (day, following))
    require(a < b and a.weekday() < 5 and b.weekday() < 5, "SESSION_DAY")
    holiday = any((a + timedelta(days=d)).weekday() < 5 for d in range(1, (b - a).days))
    friday = a.weekday() == 4
    return dict(H=holiday, F=friday, B=holiday or friday)


def blocked_dates():
    out = {k: set() for k in CODES}
    for i, (d, n) in enumerate(zip(DAYS, DAYS[1:])):
        if d[:4] != n[:4]:
            continue
        for key, v in skip(d, n).items():
            if v:
                out[key].add(i)
    return out


BLOCKS = blocked_dates()


def allowed():
    parent.allowed()
    require(not any((STAGE / name).exists() for name in ("PAUSE", "BLOCKED")), "PAUSED")


def provenance():
    return {
        f.name: src.digest(f)
        for f in (
            HERE / "break-plan.json",
            HERE / "next_breaks.py",
            PREV / "solo_paths.py",
            PREV / "collection.json",
            HERE / "next_collect.py",
            s.source.SPECIAL / "use.json",
            src.RULES,
        )
    }


def signals(n):
    entries = {}
    for i, row in enumerate(reference(n), BATCHES[n][0]):
        m = row["markets"][CU]
        if isinstance(m, dict) and "C05" in m["events"]:
            entries[i] = m["events"]["C05"]
    return entries


def seam(kind, earlier, opening):
    a = earlier % 1440
    b = opening % 1440
    if kind:
        require(a == 900 and b in (540, 1260), "DATE_OPEN")
        return "exchange"
    if b == 540:
        require(a == 60, "AFTER_NIGHT")
        return "morning"
    require((a, b) in ((615, 630), (690, 810)), "BREAK")
    return "recess"


def gaps(x, tape, i, anchor):
    u = anchor["paths"]["base"]
    if isinstance(u, str):
        return []
    first = u["start"]
    key = anchor["month"]
    mult = anchor["side"] * market.costs(CU)[0].mult
    previous = None
    events = []
    for d in range(i, i + len(u["marks"])):
        first_bar = True
        for t, r in tape[d, CU, key].items():
            if t < first:
                continue
            require(t <= u["end"] and r[6] > 0, "SPAN")
            if previous:
                earlier = previous[0] + 5
                require(earlier <= t, "TIME")
                if t > earlier:
                    group = seam(first_bar, earlier, t)
                    move = (r[2] - previous[5]) * mult
                    events.append([DAYS[d], group, earlier, t, move, int(t == u["end"] and u["gap"])])
            first_bar = False
            previous = r
            if t == u["end"]:
                require([v[3:5] for v in events if v[1] == "exchange"] == [v[:2] for v in u["carry"]], "EXACT_GAPS")
                return events
    raise ValueError("OPEN_END")


def make(n, x, tape, pace):
    items = []
    for i, old in signals(n).items():
        a = s.sample(x, i, CU)[0]
        require(a.symbol == old["month"], "DELIVERY")

        def proposal(frame):
            return original_paths.proposal(frame, tape, i, a, a.am, "C05", old["side"])

        base = proposal(x)
        require(base == old, "MATCH")
        changed = {}
        for k in CODES:
            if not any(i <= d <= i + 15 for d in BLOCKS[k]):
                continue
            frame = copy(x)
            frame.final = x.final | BLOCKS[k]
            alt = proposal(frame)
            for case, path in alt["paths"].items():
                if isinstance(path, dict) and path["reason"] == "cut" and DAYS.index(path["through"]) in BLOCKS[k]:
                    path["reason"] = "calendar"
                if old["paths"][case] != path:
                    changed.setdefault(k, {})[case] = path
        items.append(dict(i=i, gaps=gaps(x, tape, i, old), paths=changed))
        pace.pace()
    return items


def validate(n, doc):
    old = signals(n)
    require(doc["index"] == n and [q["i"] for q in doc["items"]] == list(old), "INDEX")
    for row in doc["items"]:
        i = row["i"]
        original = old[i]["paths"]
        event = original["base"]
        seen = []
        for day, g, prev, current, amount, stop in row["gaps"]:
            require(
                isinstance(event, dict)
                and day in DAYS
                and event["start"] < prev < current <= event["end"]
                and g == seam(g == "exchange", prev, current)
                and stop in (0, 1),
                "SEAM",
            )
            if g == "exchange":
                seen.append([current, amount])
        require(seen == ([] if isinstance(event, str) else [v[:2] for v in event["carry"]]), "DAILY_MARKS")
        for k, changes in row["paths"].items():
            for case, path in changes.items():
                prior = original[case]
                require(
                    isinstance(prior, dict)
                    and path["start"] == prior["start"] <= path["end"] <= prior["end"]
                    and path["end"] % 1440 == 885
                    and path["reason"] == "calendar"
                    and DAYS.index(path["through"]) in BLOCKS[k]
                    and prior["marks"][: len(path["marks"]) - 1] == path["marks"][:-1],
                    "CALENDAR",
                )
    return {CU: len(old)}


def worker(n):
    signal.alarm(650)
    allowed()
    require(not INDEX.exists() and provenance() == read(STAGE / "inputs.json"), "LOCKED")
    items = []
    if signals(n):
        x = s.create(n)
        x.group = (CU,)
        pace = src.Pacer()
        require(all(p == CU for p, k in x.keys()), "COPPER_ONLY")
        with market.history(x.days[-1], "CLOSED_ARCHIVE") as api:
            tape = s.gather(x, api, pace)
        items = make(n, x, tape, pace)
    allowed()
    doc = dict(index=n, items=items)
    validate(n, doc)
    publish(part(STAGE, n), doc)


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
    if verify:
        meta = read(INDEX)
    else:
        meta = dict(
            inputs=read(STAGE / "inputs.json"),
            parts=[read(STAGE / f"{n:02}.done.json") for n in range(len(BATCHES))],
            series=[read(part(STAGE, n)) for n in range(len(BATCHES))],
        )
    require(len(meta["parts"]) == len(meta["series"]) == 24 and meta["inputs"] == provenance(), "PROVENANCE")
    book = {}
    for n, (record, doc) in enumerate(zip(meta["parts"], meta["series"], strict=True)):
        require(validate(n, doc) == record["matched"] and n == record["index"], "PART")
        if not verify:
            require(src.digest(part(STAGE, n)) == record["digest"], "STAGE")
        for row in doc["items"]:
            book[row["i"]] = row
    require(len(book) == 55 and sum(m["matched"][CU] > 0 for m in meta["parts"]) == 19, "SOURCE")
    publish(INDEX, meta, verify)
    src.log("Reconciled", len(book), "C05 candidates")
    return book


def collect(limit):
    if INDEX.exists():
        return archive()
    STAGE.mkdir(parents=True, exist_ok=True)
    with (STAGE / "history.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        allowed()
        require(parent.INDEX.is_file(), "FIRST_STUDY_PENDING")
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
