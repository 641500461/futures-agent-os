"""Build immutable-order proposals with separate chronological windows and unchanged one-seat accounting."""

from __future__ import annotations
from collections import defaultdict
from types import SimpleNamespace

import hp_collect as raw
from hp_rules import (
    DAYS,
    FIRST,
    CU,
    Y,
    HOG,
    TRIAL,
    BENCH,
    RAW,
    OLD,
    style,
    variants,
    OVERLAY,
    PRODUCT,
    ANCHOR,
    require,
    read,
    src,
    source,
    Signal,
    Terms,
    throttle,
    requirements,
)
from next_book import operate, measured, ONE, ORIGINAL, LAG  # noqa:F401
from comp_book import Agenda, new_panel, add
import next_calendar_stress as control
from solo_book import stats  # noqa:F401

PREFIX = 16
require(raw.BATCHES[PREFIX - 1][1] == raw.BATCHES[PREFIX - 1][2] == FIRST[2025], "PREFIX")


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


def populate(t, records, prefix):
    t.intents = defaultdict(list)
    t.filtered = defaultdict(set)
    t.ready = defaultdict(list)
    t.review = {}
    t.copper = {}
    t.submitted = {}
    last = {}
    for n, doc in records:
        baseline = raw.original(n)["series"]
        start = raw.BATCHES[n][0]
        for i, row in enumerate(doc["series"], start):
            for p, f in row["markets"].items():
                z = baseline[i - start]["markets"][p]["z"]
                if p == CU:
                    t.copper[i] = z
                if not f["raw"]:
                    continue
                e = f["event"]
                tick = source.market.grid(p, DAYS[i]) * source.market.costs(p)[0].mult
                if p == CU and not prefix:
                    for mode, name in (("lock.none", "C05"), ("lock.friday", "audit-F")):
                        require(t.paths[i, p, name] == e["paths"][mode], "COPPER_REFERENCE")
                        t.review[i, p, name] = e["logs"].get(mode)
                for root in f["raw"]:
                    t.intents[root].append(i)
                    if p != CU and not throttle(p, i, last.get(root)):
                        continue
                    last[root] = i
                    t.ready[root].append(i)
                    for k in variants(p):
                        if RAW[k] != root:
                            continue
                        if not requirements(p, k, z):
                            t.filtered[k].add(i)
                            continue
                        q = Signal(i, p, k, "core", e["month"], e["cut"], e["side"], e["risk"], e["reserve"], tick)
                        detail = Terms(e["friction"], e["distance"], 0, z.get("week", 0), z.get("trend", 0), q.side)
                        g = e["paths"][style(k)]
                        add(t, q, g, detail)
                        t.delayed[q.key] = {**g, "base": g["delay"]}
                        t.groups[k].append(q)
                        t.review[q.key] = e["logs"].get(style(k))
    for k in TRIAL:
        t.submitted[k] = {s.i for s in t.groups[k]}
        require(
            len(t.groups[k]) == len(t.submitted[k]) and t.submitted[k] == set(t.ready[RAW[k]]) - t.filtered[k],
            "SAME_CLOCK",
        )


def build(prefix=False):
    if prefix:
        t = new_panel(SimpleNamespace(agenda=lambda scope: {}))
        t.groups = defaultdict(list)
        t.delayed = {}
        t.legacy = ()
    else:
        t, live, _ = control.initialize()
        t.groups["audit-F"] = list(live["F"].slots)
        t.groups["original"] = list(t.legacy)
        require(
            not (set(TRIAL) | set(OVERLAY.values())) & set(t.groups)
            and set(OLD) <= set(t.groups)
            and len(t.groups["C05"]) == len(t.groups["audit-F"]) == 55,
            "NAMES",
        )
    populate(t, observations(prefix), prefix)
    if prefix:
        require(all(s.i < FIRST[2025] and s.k in TRIAL for s in t.signals), "PHASE")
    else:
        for k in OVERLAY:
            t.groups[OVERLAY[k]] = [*t.groups[ANCHOR[PRODUCT[k]]], *t.groups[k]]
        require(all(any(s.p == p for s in t.legacy) for p in (HOG, Y)), "UNCHANGED_POOL")
        require(all(len(t.groups[k]) == len(t.intents["C05"]) == 55 for k in variants(CU)), "COMMON_COPPER")
    return t


def schedule(t):
    return {(k, d): view(t, [k], delay=d) for k in BENCH for d in (False, True)}


def run(a, k, c, year=2021, **kwargs):
    return operate(a[k, c == "supp_delay"], c, year, mode=ORIGINAL if k == "original" else ONE, **kwargs)
