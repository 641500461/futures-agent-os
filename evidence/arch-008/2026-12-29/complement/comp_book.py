"""Offer the inherited account a read-only schedule of signals, with a separate price lookup."""

from __future__ import annotations

from collections import defaultdict, Counter
from dataclasses import replace
from types import SimpleNamespace

from comp_rules import (
    CASES,
    DAYS,
    CORE,
    PRODUCTS,
    GROUP,
    CU,
    SPECS,
    EXITS,
    LATE,
    HOG,
    read,
    require,
    prior,
    Terms,
    Signal,
    admissible,
    source,
)
import comp_collect as observations
from quality_book import operate as book, measure  # noqa:F401


from comp_rules import HERE, PP

MODES = read(HERE / "sizing.json")["profiles"]
require(
    MODES == {n: v["mode"] if v["scope"] in ("pool", PP) else v["scope"] + ".one" for n, v in SPECS.items()},
    "ONE_LOT_EXCEPT_PP",
)


class Agenda:
    def __init__(self, panel, slots, late_delay):
        self.terms = panel.terms
        self.paths = panel.delayed if late_delay else panel.paths
        self.results = panel.results[late_delay]
        self.slots = slots
        self.memo = {}
        self.reverse = panel.reverse

    def agenda(self, scope, reverse=False, exclude=None):
        key = (reverse, exclude)
        if key not in self.memo:
            days = defaultdict(list)
            for event in self.slots:
                if event.p != exclude:
                    days[event.i].append(self.reverse[event.key] if reverse else event)
            self.memo[key] = {i: tuple(sorted(events, key=Signal.order)) for i, events in sorted(days.items())}
        return self.memo[key]


def add(panel, s, paths, z):
    require(s.key not in panel.paths and s.side in (-1, 1) and s.risk > 0 and s.reserve > 0, "DUPLICATE")
    panel.paths[s.key] = paths
    panel.reverse[s.key] = replace(s, side=-s.side)
    panel.terms[s.key] = z
    panel.signals.append(s)


def new_panel(original):
    t = SimpleNamespace(
        terms={}, paths={}, reverse={}, signals=[], results=({}, {}), views={}, coverage={}, original=original
    )
    for row in original.agenda(prior.scope(prior.PRIMARY)).values():
        for s in row:
            require(s.role == "core" and s.k == CORE[s.p] and s.cut <= 690, "REFERENCE")
            add(t, s, original.paths[s.key], original.terms[s.key])
    return t


def extend(t, r, i):
    require(r["day"] == DAYS[i], "DATE")
    for p in GROUP:
        event = r["markets"][p]
        if isinstance(event, str):
            continue
        if p == CU:
            for code, paths in event.items():
                key = (i, CU, CORE[CU])
                s = t.original.quotes[key]
                add(t, replace(s, k=code), paths, t.terms[key])
            continue
        tick = source.market.grid(p, DAYS[i]) * source.market.costs(p)[0].mult
        for code, g in event["events"].items():
            if not admissible(code, g["risk"]):
                continue
            # The inherited book uses 'core' for full-resolution path data. Timing and sleeve follow code and cut.
            s = Signal(i, p, code, "core", g["month"], g["cut"], g["side"], g["risk"], g["reserve"], tick)
            z = event["terms"]
            add(t, s, g["paths"], Terms(g["friction"], g["distance"], 0, z["week"], z["trend"], s.side))


def included(s, plan):
    if plan["scope"] not in ("pool", s.p):
        return False
    if s.p == CU:
        return s.k == plan["exit"]
    return s.k == CORE[s.p] or s.k in plan["extra"]


def prepare(t):
    t.delayed = {key: ({**g, "base": g["delay"]} if key[2] in LATE else g) for key, g in t.paths.items()}
    for name, plan in SPECS.items():
        slots = tuple(s for s in t.signals if included(s, plan))
        t.views[name] = tuple(Agenda(t, slots, delay) for delay in (False, True))
        if plan["scope"] == "pool":
            require([s for s in slots if s.p == HOG] == [s for s in t.signals if s.p == HOG], "UNCHANGED_HOG")
    return t


def build(verify=False):
    original = prior.build(verify=verify)
    t = new_panel(original)
    if verify:
        observations.archive()
    meta = read(observations.INDEX)
    for n, item in enumerate(meta["parts"]):
        f = observations.part(observations.SAVED, n)
        require(source.src.digest(f) == item["digest"], "OBSERVATION")
        lo, hi, *_ = observations.BATCHES[n]
        rows = read(f)["series"]
        require(len(rows) == hi - lo, "COMPLETE")
        for i, r in enumerate(rows, lo):
            extend(t, r, i)
    counts = Counter(s.k for s in t.signals)
    require(
        all(counts[CORE[p]] == original.coverage[p]["signals"] for p in PRODUCTS)
        and all(counts[k] == counts["CA"] for k in EXITS)
        and all(counts[k] == meta["coverage"][v[0]].get("eligible_" + k, 0) for k, v in LATE.items()),
        "FULL_COUNTS",
    )
    t.coverage = dict(counts)
    return prepare(t)


def view(t, name, case="stress"):
    return t.views[name][case == "supp_delay"]


def operate(t, name, case, first=2021, **kwargs):
    require(case in CASES, "SCENARIO")
    return book(view(t, name, case), MODES[name], case, first, **kwargs)
