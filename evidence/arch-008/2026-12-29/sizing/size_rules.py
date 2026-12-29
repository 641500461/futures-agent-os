"""Time-ordered proposals. The allocator has no argument containing a future path."""

from __future__ import annotations
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import sys
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / "transfer"
SESSION = HERE.parents[1] / "2026-12-23" / "session-study"
sys.path[:0] = [str(PREV), str(SESSION)]
import transfer_rules as old  # noqa:E402
from transfer_rules import (  # noqa:E402,F401
    PRODUCTS,
    PP,
    CU,
    HOG,
    CF,
    Y,
    DAYS,
    YEARS,
    TIERS,
    NAMES,
    BOTH,
    STARTS,
    require,
    read,
    publish,
    src,
    prior,
)
import session_source as ss  # noqa:E402
from session_ledger import tape, arm, Access  # noqa:E402
from session_collect import FEATURES, TRAILING  # noqa:E402
from session_audit import signature_check  # noqa:E402

PLAN = read(HERE / "strategy.json")
EXTRA = read(HERE / "diagnostics.json")
FOCUS = tuple(EXTRA["names"])
GROUPS = PLAN["groups"]
SPECS = {n: (g, m, p) for n, g, m, p in PLAN["plans"]}
PAIRS = PLAN["pairs"]
REFERENCE = PLAN["reference"]
GUARD = read(HERE / "guard.json")
SECOND = {f"{g}.{m}": (g, m, "pool") for g in GUARD["groups"] for m in GUARD["sizes"]}
ALL = {**SPECS, **SECOND}
require(len(ALL) == len(SPECS) + 16, "DISJOINT")
TESTS = PLAN["statistics"]
START = prior.START
CAP = 5000
CASES = (*old.SCENARIOS, *EXTRA["additional"])
FIRST = {y: next(i for i, d in enumerate(DAYS) if d[:4] == str(y)) for y in YEARS}
CORE = {p: k for p, k, t in old.SPECS[old.WITH_CU].rules}
CHANNELS = {0: ("A", "F", "H", "MA", "SA", "RA"), 1: ("P", "G", "J", "MP", "SP", "RP"), 2: ("E",)}
require(
    list(PRODUCTS) == PLAN["products"]
    and START == PLAN["seed_equity_cny"] * 100
    and list(STARTS) == PLAN["start"]
    and [DAYS[0], DAYS[-1]] == PLAN["dates"]
    and set(PLAN["sleeves"]) == {k for rr in CHANNELS.values() for k in rr}
    and len(SPECS) == len(PLAN["plans"]) == 154
    and len({(a, b) for _, a, b in PAIRS}) == len(PAIRS) == 291
    and set(FOCUS).issubset(SPECS)
    and all(a in SPECS and b in SPECS for _, a, b in PAIRS),
    "DESIGN",
)


@dataclass(frozen=True, slots=True)
class Signal:
    i: int
    p: str
    k: str
    role: str
    month: str
    cut: int
    side: int
    risk: int
    reserve: int
    tick: int

    def order(self):
        return self.cut, int(self.role != "core"), self.risk, self.p, self.k

    @property
    def key(self):
        return self.i, self.p, self.k


def triggers(p, slot, v):
    """Only recorded votes and completed features at one decision clock."""
    z = SimpleNamespace(**dict(zip(FEATURES + TRAILING, v[1], strict=True)))
    for name in CHANNELS[slot]:
        j = int(p in (PP, CF, Y)) if slot == 2 else int(name not in ("F", "G"))
        sign = v[0][j]
        if not sign or z.hot < 1 or min(z.short * sign, z.trend * sign, z.d5 * sign) <= 0:
            continue
        if name in ("H", "J") and (z.eff < 0.30 or z.flow <= 0):
            continue
        if name in ("MA", "MP") and p not in (PP, CF, Y):
            continue
        swing = name in ("SA", "SP", "E") or (name in ("RA", "RP") and z.eff >= 0.30)
        yield name, sign, "swing" if swing else "day"


def included(group, s):
    core = group["core"]
    if s.p == HOG and core == "L":
        return False
    if s.role == "core":
        return core != "0" and (core != "4" or s.p != CU)
    return s.k in group["channels"]


class Panel:
    def __init__(self):
        self.quotes = {}
        self.reverse = {}
        self.paths = {}
        self.menu = {}
        self.results = {}
        self.coverage = {}
        self.archive = None

    def register(self, s, paths, rev):
        require(
            s.key not in self.quotes and s.side in (-1, 1) and min(s.risk, s.reserve, s.tick) > 0, "DUPLICATE_OR_EMPTY"
        )
        self.quotes[s.key] = s
        self.reverse[s.key] = rev
        self.paths[s.key] = paths

    def agenda(self, name, reverse=False, exclude=None):
        g, mode, p = ALL[name]
        key = (g, p, reverse, exclude)
        if key not in self.menu:
            seq = defaultdict(list)
            for s in (self.reverse if reverse else self.quotes).values():
                if (p == "pool" or s.p == p) and s.p != exclude and included(GROUPS[g], s):
                    seq[s.i].append(s)
            self.menu[key] = {i: tuple(sorted(events, key=Signal.order)) for i, events in sorted(seq.items())}
        return self.menu[key]


def build(verify=False):
    source, _ = old.build(verify=verify)
    x = Panel()
    x.archive = source
    for p in PRODUCTS:
        rows = tape(p)
        days = [r[0] for r in rows]
        offset = len(DAYS) - len(days)
        require(offset == (5 if p == HOG else 0) and tuple(days) == DAYS[offset:], "ALIGN_CALENDAR")
        mult = ss.costs(p)[0].mult
        counts = Counter()
        for j, (d, month, reason, slots) in enumerate(rows):
            i = j + offset
            tick = ss.grid(p, d) * mult
            k = CORE[p]
            e = (source.signals[p][i] or {}).get(k)
            if e:
                require(e["products"] == [p] and e["months"] == [month], "DELIVERY")
                common = (i, p, k, "core", month, e["cut"])
                terms = e["risk"], e["reserve"], tick
                sign = e["side"]
                # Keep the frozen core's original sizing in the direction placebo.
                x.register(Signal(*common, sign, *terms), e["paths"], Signal(*common, -sign, *terms))
                counts[k] += 1
            counts["archive_" + reason] += 1
            for slot, v in enumerate(slots):
                if not v:
                    continue
                counts["slots"] += 1
                if verify:
                    signature_check(p, d, month, v)
                for code, sign, role in triggers(p, slot, v):
                    terms = arm(v, sign)
                    rev = arm(v, -sign)
                    common = (i, p, code, role, month, ss.CLOCKS[slot])
                    s = Signal(*common, sign, *terms[:2], tick)
                    other = Signal(*common, -sign, *rev[:2], tick)
                    paths = Access(p, days, j, v, sign, role == "day")
                    x.register(s, {k: paths[k] for k in ("base", "delay", "reverse", "shorter", "longer")}, other)
                    counts[code] += 1
        x.coverage[p] = dict(counts)
    return x
