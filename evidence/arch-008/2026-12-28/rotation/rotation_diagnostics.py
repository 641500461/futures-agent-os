"""Pre-registered sensitivity checks. Outcome-based exclusions never feed a policy."""

from __future__ import annotations

import argparse
from collections import Counter
from rotation_rules import (
    CU,
    HOG,
    PP,
    TIERS,
    EQUAL,
    HERE,
    PRIMARY,
    PRODUCTS,
    COMMON,
    PROFILES,
    PAIRS,
    DAYS,
    RULES,
    AFTER,
    AM,
    read,
    publish,
    require,
    src,
    confirmation,
)
from rotation_source import history
from rotation_walk import panel, Panel
from rotation_eval import RESULT, replay, accounts, difference, label
from rotation_breadth import OUT as BREADTH, compete
from spread_account import identity
from focus_eval import BOTH, concentration

OUT = HERE / "diagnostics.json.gz"
PLAN = read(HERE / "diagnostics.json")
TIMING = PLAN["timing"]
require(
    TIMING["market"] == CU and TIMING["budget"] == TIERS[CU] == EQUAL and TIMING["delay_minutes"] == [0, 5, 10, 15],
    "MINUTES",
)


def clone(x, replace):
    return Panel(x.days, {k: tuple(replace(i, k, e) if e else e for i, e in enumerate(v)) for k, v in x.tables.items()})


def drop_delivery(x, book, p, name, c):
    years = book.metric["annual"]
    year = min(years, key=lambda y: (-years[y], y))
    if years[year] <= 0:
        year = None
    by_month = Counter()
    for t in book.orders:
        if book.days[t.begin][:4] != year:
            by_month[t.months[0]] += t.priced.net
    months = sorted((s for s, v in by_month.items() if v > 0), key=lambda code: (-by_month[code], code))[:3]
    raw = book.metric["net"] - years.get(year, 0) - sum(by_month[s] for s in months)
    test = clone(x, lambda i, k, e: False if x.days[i][:4] == year or e["months"][0] in months else e)
    after = replay(test, p, name, c)
    require(
        all(t.months[0] not in months and after.days[t.begin][:4] != year for t in after.orders), "DELIVERY_REMOVED"
    )
    return dict(
        year=year or "",
        contributions={s: by_month[s] for s in months},
        direct=raw,
        retraded=after.metric["net"],
        count=after.metric["trades"],
        breach=after.metric["breach"],
    )


def moved(x, key, delay):
    require(delay in TIMING["delay_minutes"], "CLOCK_DELAY")
    if not delay:
        return x
    name = "delay" if delay == 15 else "plus" + str(delay)

    def update(v):
        if not v:
            return v
        return dict(v, paths=dict(v["paths"], base=v["paths"][name]))

    return Panel(x.days, {key: tuple(update(v) for v in x.tables[key])})


def vetoes(x, key, c, original):
    out = []
    seq = x.tables[key]
    for t in original.orders:
        i = t.begin
        test = Panel(x.days, {key: (*seq[:i], False, *seq[i + 1 :])})
        y = replay(test, CU, identity(key, EQUAL), c)
        d = original.days[i]
        require(all(r.begin != i for r in y.orders), "VETO")
        out.append(
            dict(
                day=d,
                month=t.months[0],
                excluded=t.priced.net,
                count=len(y.orders),
                net=y.metric["net"],
                calendar=y.metric["annual"][d[:4]],
                positive=sum(n > 0 for n in y.metric["annual"].values()),
                breach=y.metric["breach"],
                dd=y.metric["dd"],
            )
        )
    return out


def timing(x, pace):
    out = {}
    for k in TIMING["rules"]:
        s = identity(k, EQUAL)
        out[k] = {}
        for c in BOTH:
            b = replay(x, CU, s, c)
            cases = {}
            for step in TIMING["delay_minutes"]:
                shift = moved(x, k, step)
                y = replay(shift, CU, s, c)
                if step == 15:
                    z = replay(x, CU, s, "delay" if c == "base" else "combined")
                    require(z.net == y.net and z.cash == y.cash and len(z.orders) == len(y.orders), "DELAY_ENDPOINT")
                changes, _ = difference(b, y)
                cases[str(step)] = dict(metrics={**y.metric, **concentration(y)}, changes=changes)
            out[k][c] = dict(shifts=cases, miss=vetoes(x, k, c, b))
            pace.pace()
    return out


def phase_counts(rows):
    out = Counter()
    for r in rows:
        v = r["markets"][CU]
        if isinstance(v, str):
            continue
        z = v["facts"]
        if not z["breakout"]:
            continue
        post, why = confirmation(z["post"], AFTER, True)
        early, _ = confirmation(z["pre"], AM, False)
        for name in ("all", "narrow") if z["narrow"] else ("all",):
            out[name + "_initial"] += 1
            out[name + "_" + why] += 1
            out[name + "_early"] += int(early is not None)
            out[name + "_either"] += int(post is not None or early is not None)
            out[name + "_both"] += int(post is not None and early is not None)
            if post:
                out[name + "_" + str(post)] += 1
    return out


def regimes(x, rows):
    flags = []
    switches = Counter()
    previous = None
    for i, r in enumerate(rows):
        v = r["markets"][HOG]
        if isinstance(v, str):
            flags.append(None)
            continue
        branch = "H0" if v["facts"]["strong"] else "H1"
        flags.append(branch)
        switches[branch] += 1
        if previous is not None and previous != branch:
            switches["to_" + branch] += 1
        previous = branch
        require(x.tables["T1"][i] == x.tables[branch][i] and not x.tables["H1" if branch == "H0" else "H0"][i], "STATE")
    out = {}
    for c in BOTH:

        def take(k):
            return replay(x, HOG, identity(k, TIERS[HOG]), c)

        joint = take("T1")
        details = {}
        for k in ("H0", "H1"):
            alone = take(k)
            positions = {r.begin: r.priced.net for r in joint.orders if flags[r.begin] == k}
            outside = {r.begin: r.priced.net for r in alone.orders}
            require(all(positions[i] == outside[i] for i in positions.keys() & outside.keys()), "BRANCH_PRICE")
            common = positions.keys() & outside.keys()
            removed = outside.keys() - positions.keys()
            added = positions.keys() - outside.keys()
            annual = Counter()
            for ix, v in positions.items():
                annual[DAYS[ix][:4]] += v
            details[k] = dict(
                count=len(positions),
                net=sum(positions.values()),
                annual=annual,
                alone=len(outside),
                solo_net=sum(outside.values()),
                kept=len(common),
                removed=len(removed),
                added=len(added),
                removed_net=sum(outside[i] for i in removed),
                added_net=sum(positions[i] for i in added),
            )
        require(
            sum(v["net"] for v in details.values()) == joint.metric["net"]
            and sum(v["count"] for v in details.values()) == len(joint.orders),
            "BRANCH_SUM",
        )
        out[c] = details
    return dict(sessions=switches, branches=out)


def low_churn(x):
    table = {}
    for c in BOTH:
        perf = {}
        for k in RULES[PP]:
            if not k.startswith("P") and k != "L0":
                continue
            book = replay(x, PP, identity(k, TIERS[PP]), c)
            m = book.metric
            perf[k] = dict(
                trades=len(book.orders),
                cost=m["fee"] + m["slip"],
                gross=m["gross"],
                net=m["net"],
                eligible=book.signals,
                held=book.held_signals,
                nights=m["overnights"],
                active=m["exposed"],
                avg_nights=round(m["overnights"] / len(book.orders), 3) if book.orders else None,
                months=len(set(v.months[0] for v in book.orders)),
                time_exits=m["exits"].get("time", 0),
            )
        table[c] = perf
    return table


def leave_market(panels, pooled, pace):
    out = {}
    for k in COMMON:
        out[k] = {}
        for c in BOTH:
            detail = {}
            ref = pooled[k]["small"]["all"]["metrics"][c]["net"]
            for p in PRODUCTS:
                sample, _ = compete(panels, [q for q in PRODUCTS if q != p], k, "small", c)
                require(all(r.products[0] != p for r in sample.orders), "MARKET_OMITTED")
                m = sample.metric
                detail[p] = dict(
                    trades=m["trades"],
                    net=m["net"],
                    difference=m["net"] - ref,
                    dd=m["dd"],
                    breach=m["breach"],
                    years=sum(v > 0 for v in m["annual"].values()),
                )
            out[k][c] = detail
        pace.pace()
    return out


def check_reference(rows, states, results):
    counters = Counter()
    for rule, name in (
        ("C0", "all_initial"),
        ("C1", "all_early"),
        ("C2", "all_either"),
        ("C3", "narrow_either"),
        ("B0", "narrow_initial"),
        ("B1", "narrow_confirmed"),
        ("B2", "all_confirmed"),
    ):
        n = results["products"][CU][identity(rule, EQUAL)]["metrics"]["base"]["signals"]
        require(n == states[name], "TIMING_COUNT")
        counters[rule] = n
    for p in PROFILES:
        parent = PROFILES[p][0]
        require((parent, "X") in PAIRS[p] or [parent, "X"] in PAIRS[p], "PROFILE")
        for c in BOTH:
            effect = results["changes"][p][parent + "_X"][c]
            require(
                effect["delta"]
                == results["products"][p][label(p)]["metrics"][c]["net"]
                - results["products"][p][identity(parent, TIERS[p])]["metrics"][c]["net"],
                "PROFILE_NET",
            )
    require(len(rows) == len(DAYS) and set(PROFILES) == set(PRODUCTS) - set(PRIMARY), "SCOPE")
    return counters


def run(check=False):
    rows = history()
    x = {p: panel(rows, p) for p in PRODUCTS}
    pace = src.Pacer()
    scores = read(RESULT)
    phases = phase_counts(rows)
    check_reference(rows, phases, scores)
    excluded = {}
    for p in PRODUCTS:
        excluded[p] = {}
        for name in accounts(p):
            excluded[p][name] = {}
            for c in BOTH:
                original = replay(x[p], p, name, c)
                excluded[p][name][c] = drop_delivery(x[p], original, p, name, c)
            pace.pace()
    data = dict(
        phases=phases,
        timing=timing(x[CU], pace),
        excluded=excluded,
        regimes=regimes(x[HOG], rows),
        holding=low_churn(x[PP]),
        omission=leave_market(x, read(BREADTH)["pooled"], pace),
    )
    publish(OUT, data, check)
    print(
        "vetoes",
        sum(len(v["miss"]) for q in data["timing"].values() for v in q.values()),
        "delivery tests",
        sum(len(v) * 2 for v in excluded.values()),
        "market omissions",
        len(COMMON) * len(PRODUCTS) * 2,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
