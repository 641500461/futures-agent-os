"""Optional bounded TqSdk collection, separate from all scoring and weekly jobs."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, UTC
import fcntl
from functools import lru_cache
import resource
import signal
import subprocess
import sys
import time

from focus_rules import (
    CU,
    HOG,
    PP,
    DAYS,
    YEARS,
    PLAN,
    HERE,
    PREV,
    WORK,
    DESK,
    PRODUCTS,
    market,
    require,
    prior,
    publish,
    read,
    src,
    diagnostics,
    vote,
)
from panel import Panel
from spread_collect import gather, check, inputs, part, DEST
from spread_paths import proposal
from spread_signals import sample

ARCHIVE = HERE / "receipts"
STAGE = WORK / "history"


def spans():
    """Three small panels per year. Futures needed for exits never cross a year boundary."""
    cells = []
    for y in YEARS:
        indices = [i for i, d in enumerate(DAYS) if int(d[:4]) == y]
        for j in range(3):
            a = indices[0] + j * len(indices) // 3
            b = indices[0] + (j + 1) * len(indices) // 3
            end = min(b + 15, indices[-1] + 1)
            require((end - a + 4) * 93 <= 10000, "REQUEST_SIZE")
            cells.append((a, b, end, indices[-1]))
    require([i for a, b, _, _ in cells for i in range(a, b)] == list(range(len(DAYS))), "OVERLAP")
    return cells


class Focus(Panel):
    def keys(self):
        # Only the front can be held. A change in the main closes it at the old month's open.
        m = defaultdict(set)
        for p in PRODUCTS:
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


def segment(n):
    lo, hi, end, last = spans()[n]
    labels = prior.dates()[1]
    days = DAYS[:end]
    front = {d: {p: labels[p][d][0] for p in PRODUCTS if d in labels[p]} for d in days}
    width = {(i, p): labels[p][d][1] for i, d in enumerate(days) for p in PRODUCTS if d in labels[p]}
    x = Focus(days, front, lo, hi, {last}, width)
    # sample() has optional far-leg features. Only PP needs or requests its later month.
    for p in (HOG, CU):
        for i in range(lo, hi):
            if x.primary(i, p):
                x.daily[p, x.codes(i, p)[1]] = {}
    return x


def bindings():
    files = [HERE / f for f in ("strategy.txt", "strategy.json", "focus_source.py", "focus_rules.py")]
    files += [PREV / f for f in ("collection.json", "control-paths.json.gz")]
    files += [part(DEST, k) for k in range(24)]
    require(read(PREV / "collection.json")["inputs"] == inputs(), "PREVIOUS_RESEARCH")
    return {str(f.relative_to(prior.ROOT)): src.digest(f) for f in files}


def allowed():
    check()
    c = PLAN["inputs"]
    require(c["sdk"] == "3.10.2" and c["use"] == ["RESEARCH", "BACKTEST"] and c["seconds"] == [300, 86400], "HISTORY")
    require(
        c["kind"] == "CLOSED_ARCHIVE"
        and c["local_only"]
        and not any(c[k] for k in ("raw_persistence", "redistribution", "order_authority", "simulation_promotion")),
        "ONLY_HISTORY",
    )
    require(datetime.fromisoformat(PLAN["recorded"]) <= datetime.now(UTC), "START")
    require(not any((d / f).exists() for d in (STAGE, WORK) for f in ("PAUSE", "BLOCKED")), "STOP")


@lru_cache(maxsize=1)
def anchors(y):
    # Reconcile aligned previous opportunities. None means no prior paired reference.
    rows = [r for k in range(4 * y, 4 * y + 4) for r in read(part(DEST, k))["series"]]
    controls = read(PREV / "control-paths.json.gz")["data"]
    hog = [r for c in controls[2 * y : 2 * y + 2] for r in c["rows"]]
    require([q["day"] for q in rows] == [d for d in DAYS if int(d[:4]) == YEARS[y]], "REFERENCE_DATES")
    return {r["day"]: (r["markets"], v) for r, v in zip(rows, hog, strict=True)}


def compare(p, codes, event, target, counter):
    """An old price-only H1 may be missing just because the old paired study required corn."""
    if target is None:
        require(p == HOG, "REFERENCE")
        return
    key, ref = {HOG: ("H1", "price"), PP: ("F2", "T4"), CU: ("C1", "Q1")}[p]
    counter["old_dates"] += 1
    require((key in codes) == (ref in target), "ANCHOR_DATES")
    if key in codes:
        require(prior.encode(event) == prior.encode(target[ref]), "ANCHOR_EXECUTION")
        counter["old_triggers"] += 1


def simulate(x, tape, pace):
    out = []
    ref = anchors(YEARS.index(int(x.days[x.lo][:4])))
    for i in range(x.lo, x.hi):
        d = x.days[i]
        earlier, hog = ref[d]
        today = {}
        for p in PRODUCTS:
            cnt = x.stats[p]
            frame = sample(x, i, p)
            prev = earlier.get(p)
            require((prev is None) == isinstance(frame, str), "SAMPLE_DATES")
            if isinstance(frame, str):
                cnt["skip_" + frame] += 1
                today[p] = frame
                continue
            a, b, z = frame
            require(z == prev["facts"], "KNOWN_FACTS")
            if p == PP:
                require((b is not None) == ("T" in prev["ready"]), "CURVE_DATES")
                if not b:
                    cnt["skip_curve"] += 1
                    today[p] = "curve"
                    continue
            cnt["ready"] += 1
            hist = [x.daily[p, a.symbol][market.minute(day)] for day in x.days[i - 21 : i]]
            facts = diagnostics(p, a, b, z, hist)
            side, codes = vote(p, facts)
            event = proposal(x, tape, i, DESK[p]["path"], side, a, None) if side else None
            compare(p, codes, event, hog if p == HOG else prev["signals"], cnt)
            cnt.update(codes)
            today[p] = dict(facts=facts, codes=codes, event=event)
        out.append(dict(day=d, markets=today))
        if not i % 4:
            pace.pace()
    return dict(bounds=x.bounds(), series=out, coverage={p: x.stats[p] for p in PRODUCTS})


def worker(n):
    signal.alarm(600)
    allowed()
    require(not (HERE / "collection.json").exists() and read(STAGE / "inputs.json") == bindings(), "SOURCE_CHANGED")
    x = segment(n)
    pace = src.Pacer()
    with market.history(x.days[-1], "CLOSED_ARCHIVE") as api:
        tape = gather(x, api, pace)
    body = simulate(x, tape, pace)
    allowed()
    pace.pace()
    publish(part(STAGE, n), dict(index=n, **body))


def validate(n, obj):
    lo, hi, end, _ = spans()[n]
    require(obj["index"] == n and obj["bounds"] == [DAYS[lo], DAYS[hi - 1], DAYS[end - 1]], "SHAPE")
    require([r["day"] for r in obj["series"]] == list(DAYS[lo:hi]), "SESSION_DATES")
    for p in PRODUCTS:
        q = obj["coverage"][p]
        counts = Counter()
        for r in obj["series"]:
            require(set(r["markets"]) == set(PRODUCTS), "UNIVERSE")
            v = r["markets"][p]
            if isinstance(v, str):
                counts["skip_" + v] += 1
                continue
            counts["ready"] += 1
            side, keys = vote(p, v["facts"])
            counts.update(keys)
            require(list(keys) == v["codes"], "OFFLINE_DECISION")
            e = v["event"]
            require((e is None) == (side == 0), "NO_SIGNAL")
            if e is not None:
                require(
                    e["side"] == side and e["products"] == [p] and e["months"] == [prior.lots(p, r["day"])[0]],
                    "DELIVERY",
                )
                require(len(e["paths"]) == 6, "METHODS")
        require(all(q.get(k, 0) == v for k, v in counts.items()), "FREQUENCY")


def archive(verify=True):
    manifest = HERE / "collection.json"
    origin = read(manifest) if verify else {}
    saved = origin["parts"] if verify else [read(STAGE / f"{n:02}.done.json") for n in range(len(spans()))]
    sig = bindings()
    require(sig == (origin["inputs"] if verify else read(STAGE / "inputs.json")), "INPUT_CHANGE")
    require(len(saved) == len(spans()), "MISSING_WINDOW")
    combined = {p: Counter() for p in PRODUCTS}
    for n, meta in enumerate(saved):
        path = part(ARCHIVE if verify else STAGE, n)
        require(meta["index"] == n and meta["digest"] == src.digest(path), "PART")
        obj = read(path)
        validate(n, obj)
        for p in PRODUCTS:
            combined[p].update(obj["coverage"][p])
        if not verify:
            publish(part(ARCHIVE, n), path.read_bytes())
    old = read(PREV / "collection.json")["coverage"]
    for p, c in combined.items():
        legs = ["main", "later"] if p == PP else ["main"]
        for leg in legs:
            for suffix in ("days", "bars", "5m", "empty", "empty_5m"):
                key = leg + "_" + suffix
                require(c[key] == old[p].get(key, 0), "BAR_RECONCILIATION")
        require(c["ready"] == old[p]["curve_ready" if p == PP else "ready"], "DECISION_RECONCILIATION")
        if p == HOG:
            goals = read(PREV / "control-paths.json.gz")["data"]
            require(c["old_triggers"] == sum(q["counts"].get("price", 0) for q in goals), "PARENT")
        else:
            require(c["old_triggers"] == old[p][DESK[p]["path"]], "ORIGINAL")
    publish(manifest, dict(inputs=sig, coverage=combined, parts=saved), verify)
    src.log("reconciled", len(DAYS), "days", sum(c["old_triggers"] for c in combined.values()), "replications")


def download(n):
    path = part(STAGE, n)
    meta = STAGE / f"{n:02}.done.json"
    if meta.exists():
        require(path.exists() and read(meta)["digest"] == src.digest(path), "PARTIAL_WINDOW")
        validate(n, read(path))
        return
    require(not path.exists(), "MISSING_METADATA")
    a, b, _, _ = spans()[n]
    src.log("history", n, DAYS[a], DAYS[b - 1])
    start = datetime.now(UTC)
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-B", __file__, "--worker", str(n)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=630,
            check=False,
        )
        if result.returncode == 0:
            break
        for line in result.stdout.splitlines():
            if " STOP " in line:
                src.log("status", line)
        if "denial_or_quota True" in result.stdout:
            publish(STAGE / "BLOCKED", b"Provider access review required.\n")
            raise ValueError("DENIED")
        require(
            attempt == 1
            and not path.exists()
            and any(v in result.stdout for v in ("Timeout", "ConnectionClosed", "ConnectionReset")),
            "READ_STOPPED",
        )
        time.sleep(8)
    end = datetime.now(UTC)
    validate(n, read(path))
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // (1048576 if sys.platform == "darwin" else 1024)
    publish(
        meta,
        dict(
            index=n,
            digest=src.digest(path),
            started=start.isoformat(),
            closed=end.isoformat(),
            attempts=attempt,
            peak_mib=peak,
        ),
    )
    src.log("ok", n, "seconds", round((end - start).total_seconds()), "peak_mib", peak)


def collect(through):
    if (HERE / "collection.json").is_file():
        return archive()
    STAGE.mkdir(exist_ok=True, parents=True)
    with (STAGE / "source.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (HERE / "collection.json").is_file():
            return archive()
        require(1 <= through <= len(spans()), "UPPER_BOUND")
        allowed()
        publish(STAGE / "inputs.json", bindings())
        for n in range(through):
            allowed()
            download(n)
        if through == len(spans()):
            archive(False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    cmd = parser.add_mutually_exclusive_group(required=True)
    cmd.add_argument("--worker", type=int, choices=range(len(spans())))
    cmd.add_argument("--collect-through", type=int, choices=range(1, len(spans()) + 1))
    cmd.add_argument("--check", action="store_true")
    opts = parser.parse_args()
    if opts.worker is not None:
        src.scoped(lambda: worker(opts.worker))
    elif opts.check:
        archive()
    else:
        src.scoped(lambda: collect(opts.collect_through))
