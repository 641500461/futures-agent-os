"""Post-selection check of the one passing economic candidate. Derivatives only, no live path."""

from __future__ import annotations
import argparse
from collections import defaultdict, Counter
from datetime import UTC, datetime
import fcntl
import subprocess
import sys
import time

from spread_source import HERE, DAYS, YEARS, WORK, market, prior, src, read, publish, require
from spread_collect import gather, check, inputs, windows, DEST, part
from spread_paths import proposal
from spread_signals import sample, paired, outside
from panel import Panel

HOG, CORN = "DCE.lh", "DCE.c"
GROUP = (HOG, CORN)
TESTS = ("ratio", "price")
STAGE = WORK / "delivery-controls"
OUTPUT = HERE / "control-paths.json.gz"


def bounds(n):
    require(n in range(len(YEARS) * 2), "CHUNK")
    a, _, _, _ = windows()[2 * n]
    _, b, _, last = windows()[2 * n + 1]
    upto = min(b + 10, last + 1)
    require((upto - a + 4) * 69 <= 10000, "HALF_YEAR_LENGTH")
    return a, b, upto, last


class Front(Panel):
    def keys(self):
        active = defaultdict(set)
        for p in GROUP:
            for i in range(self.lo, self.hi):
                symbol = self.primary(i, p)
                if symbol:
                    active[p, symbol].add(i)
                if i > self.lo and self.primary(i - 1, p) and self.primary(i - 1, p) != symbol:
                    active[p, self.primary(i - 1, p)].add(i)
            for i in range(self.hi, len(self.days)):
                old = self.primary(i - 1, p)
                active[p, old].add(i)
                if old != self.primary(i, p):
                    break
        return active


def segment(n):
    start, stop, upto, year_end = bounds(n)
    days = DAYS[:upto]
    labels = prior.dates()[1]
    front = {d: {p: labels[p][d][0] for p in GROUP if d in labels[p]} for d in days}
    width = {(i, p): labels[p][d][1] for i, d in enumerate(days) for p in GROUP if d in labels[p]}
    x = Front(days, front, start, stop, {year_end}, width)
    for i in range(start, stop):
        for p in GROUP:
            if x.primary(i, p):
                # This control requires no far-month input. Empty it to keep the ordinary front feature extractor.
                x.daily[p, x.codes(i, p)[1]] = {}
    return x


def standalone(a, z):
    d = outside(a.ref, a.closes[-20:])
    return d if z["am_net"] * d > 0 and z["q"] * d > 0 else 0


def slots(n):
    return [r for ix in (2 * n, 2 * n + 1) for r in read(part(DEST, ix))["series"]]


def simulate(n, x, five, pace):
    tally = Counter()
    trials = []
    original = slots(n)
    require(len(original) == x.hi - x.lo, "DATED_SPAN")
    for i, r in enumerate(original, start=x.lo):
        day = x.days[i]
        require(day == r["day"], "WINDOW_INDEX")
        f = sample(x, i, HOG)
        g = sample(x, i, CORN)
        ready = not isinstance(f, str) and not isinstance(g, str)
        prev = r["markets"].get(HOG, {})
        require(ready == ("P" in prev.get("ready", "")), "HOG_CORN_CLOCK")
        if not ready:
            trials.append(None)
            continue
        tally["available"] += 1
        a, _, z = f
        b = g[0]
        require(z == prev["facts"] and g[2] == r["markets"][CORN]["facts"], "SIGNAL_ANCHOR")
        ratio = paired(a, b, z)["P2"]
        target = prev["signals"].get("P2")
        require(ratio == (target["side"] if target else 0), "RELATIVE_BREAK")
        if ratio:
            # Same prices, two different source windows. Compare every path, including non-entries.
            repeat = proposal(x, five, i, "P2", ratio, a, b)
            require(prior.encode(target) == prior.encode(repeat), "REPLICATE_SIGNAL_CASH")
            tally["paired"] += 1
        cases = {}
        for tag, sign in zip(TESTS, (ratio, standalone(a, z)), strict=True):
            if sign:
                cases[tag] = proposal(x, five, i, "P2", sign, a, None)
                tally[tag] += 1
        trials.append(cases)
        if i % 6 == 0:
            pace.pace()
    return dict(
        index=n,
        first=x.days[x.lo],
        last=x.days[x.hi - 1],
        counts=tally,
        coverage={p: x.stats[p] for p in GROUP},
        rows=trials,
    )


def validate():
    check()
    cfg = read(HERE / "controls.json")["inputs"]
    require(
        cfg["seconds"] == [300, 86400]
        and cfg["local_only"]
        and not cfg["raw_persistence"]
        and (cfg["first"], cfg["last"]) == (DAYS[0], DAYS[-1]),
        "USE",
    )
    require(not (STAGE / "BLOCKED").exists() and not (STAGE / "PAUSE").exists(), "STOP")
    require(read(HERE / "collection.json")["inputs"] == inputs(), "BINDINGS")
    return {k: src.digest(HERE / k) for k in ("spread_control_source.py", "controls.json", "collection.json")}


def worker(n):
    require(not OUTPUT.exists(), "CONTROL_ARCHIVED")
    require(read(STAGE / "origin.json") == validate(), "ORIGIN")
    x = segment(n)
    pace = src.Pacer()
    with market.history(x.days[-1], "CLOSED_ARCHIVE") as api:
        tape = gather(x, api, pace)
    out = simulate(n, x, tape, pace)
    pace.pace()
    validate()
    publish(part(STAGE, n), out)


def reuse_archive():
    """An archived control needs neither the transient work directory nor data access."""
    from spread_account import calendar
    from spread_collect import assemble
    from spread_controls import source_panel

    data = read(OUTPUT)["data"]
    require(len(data) == 12, "CONTROL_READS")
    _, audit = source_panel(calendar(assemble(True), HOG), data, read(HERE / "collection.json")["coverage"])
    src.log("control archive verified", len(DAYS))
    return audit


def run():
    if OUTPUT.exists():
        return reuse_archive()
    STAGE.mkdir(exist_ok=True, parents=True)
    with (STAGE / "control.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if OUTPUT.exists():
            return reuse_archive()
        origin = validate()
        publish(STAGE / "origin.json", origin)
        for n in range(12):
            require(validate() == origin, "CONTROL_CHANGED")
            if part(STAGE, n).is_file():
                require(read(part(STAGE, n))["index"] == n, "PARTIAL")
                continue
            a, b, _, _ = bounds(n)
            src.log("control", n, DAYS[a], DAYS[b - 1])
            for trial in (1, 2):
                proc = subprocess.run(
                    [sys.executable, "-B", __file__, "--window", str(n)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=600,
                    check=False,
                )
                if proc.returncode == 0:
                    break
                for line in proc.stdout.splitlines():
                    if " STOP " in line:
                        src.log("read", line)
                if "denial_or_quota True" in proc.stdout:
                    publish(STAGE / "BLOCKED", b"Authorization review required.\n")
                    raise ValueError("SOURCE_DENIED")
                require(
                    trial == 1
                    and any(x in proc.stdout for x in ("Timeout", "ConnectionClosed", "ConnectionReset"))
                    and not part(STAGE, n).exists(),
                    "REQUEST_FAILED",
                )
                time.sleep(8)
            require(read(part(STAGE, n))["index"] == n, "NOT_COMPLETE")
        publish(OUTPUT, dict(closed=datetime.now(UTC).isoformat(), data=[read(part(STAGE, k)) for k in range(12)]))
        src.log("control complete", len(DAYS))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--collect", action="store_true")
    action.add_argument("--window", type=int, choices=range(12))
    args = parser.parse_args()
    src.scoped(run if args.collect else lambda: worker(args.window))
