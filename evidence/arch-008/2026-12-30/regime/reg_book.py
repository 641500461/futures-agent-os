"""Shared raw submission clocks, paired exits and state replays and registry. No decision can consume prices or account outcomes."""

from __future__ import annotations
from collections import defaultdict
from types import SimpleNamespace

import reg_collect as raw
from reg_rules import (
    PLAN,
    ANCHOR,
    DAYS,
    FIRST,
    TARGETS,
    NAMES_BY,
    SPECS,
    CORE,
    CU,
    PP,
    CF,
    HOG,
    require,
    src,
    source,
    Signal,
    Terms,
    read,
    throttle,
)
from next_book import operate, measured, ONE, ORIGINAL, LAG  # noqa: F401
from comp_book import Agenda, new_panel, add
import next_calendar_stress as control
from solo_book import stats  # noqa:F401

PREFIX = 16
COPPER = ("C05", "audit-F")
ORIGINALS = ("FL", "AV", *COPPER, "original")
COTTON = NAMES_BY[CF]
LONGS = NAMES_BY[PP]
MODES = ("", "V", "X", "VX")
SOURCE = {k + suffix: k for k in COTTON for suffix in MODES} | {k: k for k in LONGS}
TRIAL = tuple(SOURCE)
STATES = {"level": ("low", "mid", "high"), "expansion": ("contract", "normal", "expand")}
SEGMENTS = {
    k + "-" + v: (k, axis, n - 1) for k in COPPER for axis, labels in STATES.items() for n, v in enumerate(labels)
}
PRODUCT = {**{k: SPECS[root]["p"] for k, root in SOURCE.items()}, "FL": CF, "AV": PP, "C05": CU, "audit-F": CU}
OVERLAY = {k: ANCHOR[PRODUCT[k]] + "+" + k for k in TRIAL}
MAIN = (*TRIAL, *ORIGINALS, *SEGMENTS)
BENCH = (*MAIN, *OVERLAY.values())
PRODUCT.update({k: CU for k in SEGMENTS})
require(
    raw.BATCHES[PREFIX - 1][1] == raw.BATCHES[PREFIX - 1][2] == FIRST[2025]
    and {CORE[p] for p in TARGETS} == {"FL", "AV"}
    and list(COPPER) == PLAN["copper"]["names"]
    and len(set(BENCH)) == len(BENCH) == 97,
    "REGISTRY",
)


def sort_key(s):
    # An incumbent never loses a same-time reservation to a new rule.
    return s.cut, int(s.k in TRIAL), s.risk, s.p, s.k


class Clock(Agenda):
    def agenda(self, scope=None, reverse=False, exclude=None):
        token = reverse, exclude
        if token not in self.memo:
            days = defaultdict(list)
            for s in self.slots:
                if s.p != exclude:
                    days[s.i].append(self.reverse[s.key] if reverse else s)
            self.memo[token] = {i: tuple(sorted(items, key=sort_key)) for i, items in sorted(days.items())}
        return self.memo[token]


def view(t, codes=(), *, delay=False, events=None, include=False):
    members = tuple(events) if events is not None else tuple(s for code in codes for s in t.groups[code])
    require(not include, "NO_PLACEMENT")
    return Clock(t, members, delay)


def observations(prefix):
    limit = PREFIX if prefix else len(raw.BATCHES)
    live = not raw.INDEX.exists()
    if live:
        require(prefix and read(raw.STAGE / "inputs.json") == raw.provenance(), "PRESCREEN_ONLY")
    else:
        summary = read(raw.INDEX)
        require(raw.provenance() == summary["inputs"], "PROVENANCE")
    for n in range(limit):
        meta = read(raw.STAGE / f"{n:02}.done.json") if live else summary["parts"][n]
        f = raw.part(raw.STAGE if live else raw.SAVED, n)
        require(meta["index"] == n and src.digest(f) == meta["digest"], "INPUT")
        doc = read(f)
        require(raw.validate(n, doc) == meta["matched"], "FROZEN")
        yield n, doc


def populate(t, records):
    t.intents = defaultdict(list)
    t.copper = {}
    t.vetoed = defaultdict(set)
    t.first_lot = {}
    last = {}
    for n, doc in records:
        start, stop, *_ = raw.BATCHES[n]
        require(len(doc["series"]) == stop - start, "LENGTH")
        for i, row in enumerate(doc["series"], start):
            for p, obs in row["markets"].items():
                if isinstance(obs, str):
                    continue
                facts = obs["z"]
                if p == CU:
                    t.copper[i] = facts
                    continue
                tick = source.market.grid(p, DAYS[i]) * source.market.costs(p)[0].mult
                for root, e in obs["events"].items():
                    t.intents[root].append(i)
                    if not throttle(p, i, last.get(root)):
                        continue
                    last[root] = i
                    terms = Terms(e["friction"], e["distance"], 0, facts["week"], facts["trend"], e["side"])
                    for suffix in MODES if p == CF else ("",):
                        k = root + suffix
                        if "V" in suffix and facts["veto"]:
                            t.vetoed[k].add(i)
                            continue
                        q = Signal(i, p, k, "core", e["month"], e["cut"], e["side"], e["risk"], e["reserve"], tick)
                        g = e["paired"] if "X" in suffix else e["paths"]
                        add(t, q, g, terms)
                        t.delayed[q.key] = {**g, "base": g["delay"]}
                        t.groups[k].append(q)
                        if p == PP:
                            t.first_lot[q.key] = e["paired"]
    for k in TRIAL:
        require(len(t.groups[k]) + len(t.vetoed[k]) == len(t.groups[SOURCE[k]]), "CLOCK")


def build(prefix=False):
    if prefix:
        t = new_panel(SimpleNamespace(agenda=lambda scope: {}))
        t.groups = defaultdict(list)
        t.delayed = {}
        t.legacy = ()
    else:
        t, live, _ = control.initialize()
        t.groups["audit-F"] = list(live["F"].slots)
        require(
            len(t.groups["audit-F"]) == len(t.groups["C05"]) == 55
            and not (set(SEGMENTS) | set(OVERLAY.values())) & set(t.groups),
            "CONTROLS",
        )
        require(not set(TRIAL) & set(t.groups), "NAMESPACE")
        t.groups["original"] = list(t.legacy)
    populate(t, observations(prefix))
    if prefix:
        require(all(s.i < FIRST[2025] for s in t.signals), "NOT_LATER")
    else:
        for k, (base, axis, value) in SEGMENTS.items():
            t.groups[k] = [s for s in t.groups[base] if t.copper[s.i][axis] == value]
        for k in TRIAL:
            t.groups[OVERLAY[k]] = [*t.groups[ANCHOR[PRODUCT[k]]], *t.groups[k]]
        require(t.groups["original"] == list(t.legacy) and len([s for s in t.legacy if s.p == HOG]) > 0, "ORIGINAL")
    return t


def schedule(t):
    return {(k, d): view(t, [k], delay=d) for k in BENCH for d in (False, True)}


def run(a, k, c, year=2021, **kwargs):
    return operate(a[k, c == "supp_delay"], c, year, mode=ORIGINAL if k == "original" else ONE, **kwargs)
