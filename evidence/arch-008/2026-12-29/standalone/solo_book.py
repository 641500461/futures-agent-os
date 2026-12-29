"""Construct isolated agendas; replay shared-capital rules with unchanged calendars, fees and limits."""

from __future__ import annotations
from collections import Counter, defaultdict
from types import SimpleNamespace
from solo_rules import (
    DAYS,
    FIRST,
    YEARS,
    CORE,
    GROUP,
    PRODUCTS,
    HOG,
    SPECS,
    PP,
    CONTROL,
    Signal,
    Terms,
    prior,
    require,
    read,
    src,
    source,
)
import solo_collect as raw
from comp_book import Agenda, new_panel, add
from quality_book import operate as account, validate, measure
from quality_reference import replay
from comp_reference import same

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
        for i, row in enumerate(doc["series"], lo):
            extend(t, row, i)
            if prefix:
                continue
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
            and all(t.coverage.get(k, 0) == meta["coverage"][v["p"]].get(k, 0) for k, v in SPECS.items()),
            "COUNTS",
        )
    else:
        require(all(s.i < FIRST[2025] and s.k in SPECS for s in t.signals), "PREFIX_ONLY")
    t.delayed = {k: ({**g, "base": g["delay"]} if k[2] in SPECS else g) for k, g in t.paths.items()}
    t.groups = defaultdict(list)
    for e in t.signals:
        t.groups[e.k].append(e)
    t.legacy = tuple(e for e in t.signals if e.k in CORE.values())
    return t


def view(t, codes=(), *, calendar=None, include=False, delay=False, events=None):
    choices = tuple(codes)
    if events is not None:
        slots = tuple(events)
    elif calendar is not None:
        slots = tuple(
            e
            for year, keys in calendar.items()
            for key in keys
            for e in t.groups[key]
            if FIRST[year] <= e.i < FIRST.get(year + 1, len(DAYS))
        )
    else:
        slots = tuple(s for k in choices for s in t.groups[k])
    if include:
        require(all(s.k in SPECS for s in slots), "NEW_ONLY")
        slots = (*t.legacy, *slots)
        require([s for s in slots if s.p == HOG] == [s for s in t.legacy if s.p == HOG], "HS")
    return Calendar(t, slots, delay)


def operate(w, case, year=2021, *, mode=ONE, last=None, check=False, **kwargs):
    hi = FIRST[last + 1] if last is not None and last < YEARS[-1] else len(DAYS)
    partial = hi != len(DAYS)
    b = account(w, mode, case, year, span=(FIRST[year], hi), audit=not partial, **kwargs)
    if partial:
        require(all(o.end < len(b.days) for o in b.orders), "CLOSED_ONLY")
        b.shared = validate(b, 1, "one", case)
        b.execution = case
    require(all(o.quantity == 1 or (mode == ORIGINAL and o.signal.p == PP) for o in b.orders), "ONE_LOT")
    if check:
        choices = {y: mode for y in YEARS if year <= y <= (last or YEARS[-1])}
        cash, fills, control = replay(w, choices, case)
        same(fills, b)
        require(b.net == cash[FIRST[year] : hi] and all(b.shared[k] == v for k, v in control.items()), "DOUBLE_ENTRY")
    return b


def risk_ok(b):
    return not any(b.shared[k] for k in ("margin_days", "cohort_over")) and all(
        -o.priced.net <= o.cap and o.risk <= o.cap and o.reserve <= o.before for o in b.orders
    )


def stats(b):
    """Partial-period statistics do not copy any future stage, cash flow or position."""
    high = value = dd = 0
    annual = Counter()
    counts = Counter()
    for d, x in zip(b.days, b.net, strict=True):
        value += x
        high = max(high, value)
        dd = max(dd, high - value)
        annual[d[:4]] += x
        counts[d[:4]] += 0
    for o in b.orders:
        counts[b.days[o.begin][:4]] += 1
    wins = sorted((o.priced.net for o in b.orders if o.priced.net > 0), reverse=True)
    require(sum(o.priced.net for o in b.orders) == value, "CLOSED_CASH")
    return dict(
        net=value,
        dd=dd,
        trades=len(b.orders),
        annual=dict(annual),
        counts=dict(counts),
        positive_years=sum(v > 0 for v in annual.values()),
        ex1=value - sum(wins[:1]),
        ex3=value - sum(wins[:3]),
        safe=risk_ok(b),
        flow=dict(b.flow),
    )


def measured(b):
    row = measure(b)
    plain = stats(b)
    require(all(row[k] == plain[k] for k in ("net", "dd", "trades", "annual", "counts", "ex1", "ex3")), "CROSS_CHECK")
    row.update(safe=plain["safe"], positive_years=plain["positive_years"])
    return row
