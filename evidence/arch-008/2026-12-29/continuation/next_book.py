"""Construct isolated agendas; replay shared-capital rules with unchanged calendars, fees and limits."""

from __future__ import annotations
from collections import Counter, defaultdict
from types import SimpleNamespace
from next_rules import (
    DAYS,
    FIRST,
    CU,
    CORE,
    GROUP,
    PRODUCTS,
    HOG,
    SPECS,
    CONTROL,
    Signal,
    Terms,
    prior,
    require,
    read,
    src,
    source,
)
import next_collect as raw
from comp_book import Agenda, new_panel, add
import solo_book as previous
from solo_book import operate, stats, measured, risk_ok  # noqa:F401

ONE = "old5.one"
ORIGINAL = "pp.normal"
PREFIX = 16
LAG = ("plus5_stress", "plus10_stress", "combined")
require(raw.BATCHES[PREFIX - 1][1] == raw.BATCHES[PREFIX - 1][2] == FIRST[2025], "SPLIT")


def priority(s):
    return s.cut, int(s.k in SPECS), s.risk, s.p, s.k


class Calendar(Agenda):
    """At equal time keep the original first; all new ties use only known initial risk."""

    def agenda(self, scope=None, reverse=False, exclude=None):
        token = reverse, exclude
        if token not in self.memo:
            days = defaultdict(list)
            for event in self.slots:
                if event.p != exclude:
                    days[event.i].append(self.reverse[event.key] if reverse else event)
            self.memo[token] = {i: tuple(sorted(group, key=priority)) for i, group in sorted(days.items())}
        return self.memo[token]


def extend(t, r, i):
    require(r["day"] == DAYS[i], "DAY")
    for p, record in r["markets"].items():
        if isinstance(record, str):
            continue
        tick = source.market.grid(p, DAYS[i]) * source.market.costs(p)[0].mult
        for code, g in record["events"].items():
            spec = SPECS[code]
            z = record["slots"][spec["slot"]]
            require(p == spec["p"], "CONTRACT_SCOPE")
            s = Signal(i, p, code, "core", g["month"], g["cut"], g["side"], g["risk"], g["reserve"], tick)
            add(t, s, g["paths"], Terms(g["friction"], g["distance"], 0, z["week"], z["trend"], s.side))


def build(*, prefix=False, verify=False):
    """Prefix loading never reads a standalone post-2024 observation or aggregate."""
    if prefix:
        t = new_panel(SimpleNamespace(agenda=lambda scope: {}))
        staged = not raw.INDEX.is_file()
        folder = raw.STAGE if staged else raw.SAVED
        if staged:
            require(raw.provenance() == read(raw.STAGE / "inputs.json"), "FROZEN_INPUTS")
        last = PREFIX
    else:
        t = new_panel(prior.build(verify=verify))
        if verify:
            raw.archive()
        meta = read(raw.INDEX)
        require(raw.provenance() == meta["inputs"], "PROVENANCE")
        folder = raw.SAVED
        last = len(raw.BATCHES)
    t.digests = []
    t.regimes = {}
    for n in range(last):
        f = raw.part(folder, n)
        if prefix:
            # This proof stays reproducible after the temporary provider directory is removed.
            if staged:
                require(src.digest(f) == read(raw.STAGE / f"{n:02}.done.json")["digest"], "TEMPORARY")
        else:
            require(src.digest(f) == meta["parts"][n]["digest"], "SOURCE")
        t.digests.append(src.digest(f))
        doc = read(f)
        if prefix:
            raw.validate(n, doc)
        lo, hi, *_ = raw.BATCHES[n]
        require(len(doc["series"]) == hi - lo, "RANGE")
        controls = raw.controls(n)["series"] if not prefix else []
        ref = raw.reference(n) if not prefix else []
        for i, row in enumerate(doc["series"], lo):
            extend(t, row, i)
            if prefix:
                continue
            old_cu = ref[i - lo]["markets"][CU]
            if isinstance(old_cu, dict):
                z = row["markets"][CU]["slots"]["A"]
                t.regimes[i] = z
                if "C05" in old_cu["events"]:
                    event = old_cu["events"]["C05"]
                    require(z["c05"] == event["side"], "C05_SIDE")
                    previous.extend(
                        t, {"day": DAYS[i], "markets": {CU: {"slots": {"A": z}, "events": {"C05": event}}}}, i
                    )
            for p in GROUP:
                key = (i, p, CORE[p])
                if key in t.paths:
                    old = controls[i - lo]["markets"][p]
                    expected = source.unpack(p, old)[CONTROL[p]]
                    require(t.paths[key] == expected["paths"], "CORE_PATHS")
    t.coverage = dict(Counter(e.k for e in t.signals))
    if not prefix:
        require(
            all(t.coverage[CORE[p]] == t.original.coverage[p]["signals"] for p in PRODUCTS)
            and t.coverage["C05"] == meta["coverage"][CU]["reproduced"]
            and all(t.coverage.get(k, 0) == meta["coverage"][v["p"]].get(k, 0) for k, v in SPECS.items()),
            "COUNTS",
        )
    else:
        require(all(s.i < FIRST[2025] and s.k in SPECS for s in t.signals), "PREFIX_ONLY")
    t.delayed = {k: ({**g, "base": g["delay"]} if k[2] in SPECS or k[2] == "C05" else g) for k, g in t.paths.items()}
    t.groups = defaultdict(list)
    for e in t.signals:
        t.groups[e.k].append(e)
    t.legacy = tuple(e for e in t.signals if e.k in CORE.values())
    return t


def view(t, codes=(), *, include=False, delay=False, events=None):
    choices = tuple(codes)
    if events is not None:
        slots = tuple(events)
    else:
        slots = tuple(s for k in choices for s in t.groups[k])
    if include:
        require(all(s.k in SPECS for s in slots), "NEW_ONLY")
        slots = (*t.legacy, *slots)
        require([s for s in slots if s.p == HOG] == [s for s in t.legacy if s.p == HOG], "HS")
    return Calendar(t, slots, delay)
