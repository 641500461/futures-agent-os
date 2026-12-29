"""Post-results contrasts. These do not change the predeclared screen or portfolio."""

from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from copy import copy
from dataclasses import replace

from comp_rules import (
    HERE,
    DAYS,
    STARTS,
    CASES,
    BOTH,
    FIRST,
    PRIMARY,
    ANCHOR,
    PRODUCTS,
    CU,
    HOG,
    LATE,
    SPECS,
    require,
    read,
    publish,
    src,
)
from comp_book import build, operate, view, Agenda, book, measure
from comp_contribution import unchanged
from comp_eval import POOL, BASES
from comp_windows import window, COUNT, OUT as WINDOWS, summarize
from quality_eval import evaluate_gate
from quality_contrast import bounds
from quality_reference import replay
from comp_reference import same
from balance_eval import sample
from size_book import cost_and_path
from protect_diagnostics import fill_change
from protect_eval import aligned
from protect_labels import content

PLAN = read(HERE / "effects.json")
OUT = HERE / "effects.json.gz"
COSTS = tuple(PLAN["cases"])
FAMILY = PLAN["sample"]["account_family"]
DIFFERENCES = PLAN["sample"]["difference_family"]
require(tuple(PLAN["base"]) == BASES and PLAN["new"] == "CS.normal" and not PLAN["promotion_eligible"], "AUDIT")


def controlled(t):
    # Private schedule for the unplanned check. Never mutate first-round registry or prices.
    x = copy(t)
    x.views = {PRIMARY: t.views["CS"]}
    return x


def replace_entry(t, mode, year, c, keep, which):
    # One particular CA decision becomes CS, or the inverse. Never test fills to set priority.
    slots = []
    for s in view(t, mode).slots:
        if s.p == CU and ((s.i in keep) == which):
            s = replace(s, k="CS")
        slots.append(s)
    return book(Agenda(t, slots, False), mode, c, year)


def copper_effect(t, mode, y, c, a, b):
    path = cost_and_path(c)[0]
    names = ("start", "end", "reason", "marks", "costs", "gap", "through", "margin", "worst", "thin", "tie")

    def signature(raw):
        return raw if isinstance(raw, str) else [raw[k] for k in names]

    all_changes = []
    for s in view(t, mode).slots:
        if s.p != CU or s.i < FIRST[y]:
            continue
        u, v = (t.paths[(s.i, CU, r)][path] for r in ("CA", "CS"))
        if signature(u) != signature(v):
            all_changes.append(s.i)
    dates = []
    controls = replace_entry(t, mode, y, c, all_changes, True)
    reference = replace_entry(t, mode, y, c, all_changes, False)
    require(controls.net == b.net and reference.net == a.net, "MEDIATION")
    for i in all_changes:
        only = replace_entry(t, mode, y, c, {i}, True)
        no = replace_entry(t, mode, y, c, {i}, False)
        dates.append(dict(date=DAYS[i], alone=only.cash - a.cash, other=no.cash - a.cash))
    diff = fill_change(a, b)
    left = {z.signal.i: z for z in a.orders}
    right = {z.signal.i: z for z in b.orders}
    effects = []
    for i in sorted(left.keys() | right.keys()):
        u, v = left.get(i), right.get(i)
        if u and v and u.priced == v.priced and u.leg.end == v.leg.end and u.signal.p == v.signal.p:
            continue
        effects.append(
            dict(
                date=DAYS[i],
                was=u.signal.p if u else None,
                now=v.signal.p if v else None,
                original=u.priced.net if u else 0,
                adjusted=v.priced.net if v else 0,
                old_end=u.leg.through if u else None,
                new_end=v.leg.through if v else None,
                old_reason=u.leg.reason if u else None,
                new_reason=v.leg.reason if v else None,
            )
        )
    require(sum(r["adjusted"] - r["original"] for r in effects) == diff["delta"], "ENTRY_OFFSET")
    return dict(**diff, changed=dates, affected=effects, same_hog=unchanged(a, b)["identical"])


def late_row(a, b, n, y, c):
    """Attribution is evaluated after allocation. A weak month is never a trading signal."""
    ledger = Counter()
    for o in a.orders:
        if o.signal.p == HOG:
            for i, v in enumerate(o.priced.pnl, o.begin):
                ledger[a.days[i][:7]] += v
    contributions = Counter()
    gross = net = paid = count = 0
    for o in b.orders:
        if o.signal.k in LATE:
            count += 1
            for i, v in enumerate(o.priced.pnl, o.begin):
                contributions[b.days[i][:7]] += v
            gross += sum(p[0] for p in o.leg.marks)
            paid += sum(o.priced[:4])
            net += o.priced.net
    change = fill_change(a, b)
    same_hog = unchanged(a, b)
    weak = sum(contributions[m] for m, h in ledger.items() if h < 0)
    delta = sum(v - u for d, u, v in zip(a.days, a.net, b.net, strict=True) if ledger[d[:7]] < 0)
    displaced = change["delta"] - net
    require(sum(contributions.values()) == net == gross - paid, "FRICTION")
    return dict(
        account=n,
        year=y,
        cost=c,
        count=count,
        gross=gross,
        paid=paid,
        net=net,
        seat_effect=displaced,
        total=change["delta"],
        lost_hog=same_hog["lost"],
        hog_delta=same_hog["delta"],
        weak_months=sum(h < 0 for h in ledger.values()),
        weak_late=weak,
        weak_portfolio=delta,
        without_late=sum(b.net) - net,
    )


def diagnostic(t, x, y, pace):
    traces = {}
    added = []
    sections = {}
    copper = {}
    increments = {}
    for c in COSTS:
        after = operate(x, PRIMARY, c, y)
        own = operate(t, "CS", c, y)
        originals = {k: operate(t, k, c, y) for k in BASES}
        for name, b in ((PRIMARY, after), (ANCHOR, own)):
            a = originals[name]
            key = name + "/" + c
            copper[key] = copper_effect(t, name, y, c, a, b)
            if c not in BOTH:
                traces[key] = aligned(a, b)[1]
        for n in POOL:
            p = SPECS[n]
            if p["extra"]:
                base = own if p["exit"] == "CS" else originals[ANCHOR]
                added.append(late_row(base, operate(t, n, c, y), n, y, c))
        for name in BASES:
            for p in PRODUCTS:
                a = operate(t, name, c, y, exclude=p)
                b = originals[name]
                key = name + "/" + p + "/" + c
                difference, daily = aligned(a, b)
                gains = sorted((z for z in difference["annual"].values() if z > 0), reverse=True)
                increments[key] = dict(
                    **difference,
                    without_three_years=difference["delta"] - sum(gains[:3]),
                    without_net=sum(a.net),
                    with_net=sum(b.net),
                )
                if c in BOTH:
                    traces[key] = daily
        if c in (*BOTH, "combined"):
            net, fills, _ = replay(view(x, PRIMARY), {z: PRIMARY for z in range(y, 2027)}, c)
            require(after.net == net[FIRST[y] :], "PANEL_CROSSCHECK")
            same(fills, after)
        pace.pace()
    require(len(traces) == 26 and DIFFERENCES == 2506, "REPEATED_TESTS")
    limits = sample(traces, DIFFERENCES, pace)
    for k, r in limits.items():
        target = increments if k in increments else copper
        target[k]["bounds"] = r
        target[k]["lows"] = bounds(r)
    scores = {}
    values = {}
    for c in CASES:
        b = operate(x, PRIMARY, c, y)
        scores[c] = measure(b)
        if c in BOTH:
            values[c] = b.net
    sections["scores"] = scores
    sections["bounds"] = sample(values, FAMILY, pace)
    return dict(copper=copper, increments=increments, late=added, clock=sections)


def evaluate(check=False):
    pace = src.Pacer()
    t = build()
    x = controlled(t)
    results = {}
    for y in STARTS:
        results[str(y)] = diagnostic(t, x, y, pace)
        print("Diagnostic", y, flush=True)
    one, two = (results[str(y)]["clock"] for y in STARTS)
    gate = evaluate_gate(
        dict(metrics=one["scores"], bounds=one["bounds"], recent=two["scores"], recent_bounds=two["bounds"])
    )
    path = defaultdict(list)
    for i in range(COUNT):
        values, a, b, num = window(x, PRIMARY, i)
        for k, v in values.items():
            path[k].append(v)
        if i % 35 == 0:
            pace.pace()
    reference = read(WINDOWS)[PRIMARY]["values"]
    windows = {str(y): {k: summarize(v, FIRST[y], reference[k]) for k, v in path.items()} for y in STARTS}
    require(all(path[c] == reference[c] for c in BOTH), "SAME_TIMELY")
    publish(OUT, dict(details=results, gate=gate, windows=windows, paths=path), check)
    publish(HERE / "afternoon.csv", content([r for z in results.values() for r in z["late"]]), check)
    rows = []
    changes = []
    for y, z in results.items():
        for key, v in z["increments"].items():
            name, p, c = key.split("/")
            a = v.get("lows", [None] * 3)
            rows.append(
                dict(
                    account=name,
                    start=y,
                    market=p,
                    case=c,
                    change=v["delta"],
                    dd=v["dd"],
                    ex3=v["ex3"],
                    ex_year=v["after_year"],
                    ex_three_years=v["without_three_years"],
                    lower=a[0],
                    family=a[1],
                    wide=a[2],
                    **v["annual"],
                )
            )
        for key, v in z["copper"].items():
            for r in v["affected"]:
                changes.append(dict(start=y, account_case=key, **r))
    publish(HERE / "marginal.csv", content([{**r, "2021": r.get("2021"), "2022": r.get("2022")} for r in rows]), check)
    publish(HERE / "copper.csv", content(changes), check)
    print("Additional clock check", gate["failed"], "negative windows", windows["2021"]["plus10_stress"]["negative"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
