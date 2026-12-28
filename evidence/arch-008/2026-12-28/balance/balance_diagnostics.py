"""Decompose changes in executions, gaps, membership, and fixed calendar periods. No selection."""

from __future__ import annotations

import argparse
from math import sqrt

from balance_rules import HERE, SPECS, HOG, CF, BOTH, STARTS, read, publish, require, build, src
from balance_eval import CASH
from protect_book import operate, summary
from protect_diagnostics import revised_panel, group_by, leg_totals, fill_change
from protect_eval import healthy
from protect_missed import analyze

AUDIT = HERE / "audit.json.gz"


def interval_stats(a, b):
    """Use every aligned observation, even when one or both products are inactive."""
    require(a and len(a) == len(b), "ALIGN")
    n = len(a)
    xx = n * sum(v * v for v in a) - sum(a) ** 2
    yy = n * sum(v * v for v in b) - sum(b) ** 2
    cov = n * sum(x * y for x, y in zip(a, b, strict=True)) - sum(a) * sum(b)
    losses = [(x, y) for x, y in zip(a, b, strict=True) if x < 0]
    return dict(
        n=n,
        corr=round(cov / sqrt(xx * yy), 6) if xx * yy > 0 else None,
        loss=len(losses),
        help=sum(y > 0 for x, y in losses),
        worse=sum(y < 0 for x, y in losses),
        neutral=sum(y == 0 for x, y in losses),
        fully=sum(y >= -x for x, y in losses),
        initial=sum(x for x, y in losses),
        change=sum(y for x, y in losses),
        covered=sum(min(-x, max(0, y)) for x, y in losses),
        aggravated=sum(min(0, y) for x, y in losses),
        both=sum(x != 0 and y != 0 for x, y in zip(a, b, strict=True)),
    )


def complement(h, c, calendar):
    require(len(calendar) == len(h) == len(c), "CALENDAR")
    by_month = sorted(set(d[:7] for d in calendar))

    def group(path):
        monthly = dict.fromkeys(by_month, 0)
        for d, u in zip(calendar, path, strict=True):
            monthly[d[:7]] += u
        return list(monthly.values())

    a = group(h)
    b = group(c)
    # Interval from most recent high to first deepest trough in the independent hog book.
    level = top = cost = last_high = start = end = 0
    for i, x in enumerate(h):
        level += x
        if level >= top:
            last_high = i + 1
            top = level
        if top - level > cost:
            cost, start, end = top - level, last_high, i + 1
    require(sum(h[start:end]) == -cost, "DRAWDOWN_EPISODE")
    return dict(
        days=interval_stats(h, c),
        months=interval_stats(a, b),
        cotton_loss_months=interval_stats(b, a),
        peak_after=calendar[start] if cost else None,
        low=calendar[end - 1] if cost else None,
        draw=cost,
        during=sum(c[start:end]),
        months_list=list(zip(by_month, a, b, strict=True)),
    )


def slicing(b, kind):
    if kind == "year":
        return group_by(b, lambda t: b.days[t.begin][:4])
    if kind == "member":
        return group_by(b, lambda t: t.products[0])
    return group_by(b, lambda t: t.products[0] + ("-" if t.side < 0 else "+"))


def interaction(spec, b, daily, parts):
    rules = dict((p, k) for p, k, r in spec.rules)
    require(set(rules) == {HOG, CF}, "PAIR_ONLY")
    result = {}
    for mode in ("independent", "funded"):
        flows = {}
        for p, k in rules.items():
            if mode == "independent":
                flows[p] = daily[k]["net"]
            else:
                series = [0] * len(b.net)
                for t in b.orders:
                    if t.products[0] == p:
                        for j, v in enumerate(t.priced.pnl, t.begin):
                            series[j] += v
                require(sum(series) == parts.get(p, {}).get("net", 0), "LEG_MONTHLY")
                flows[p] = series
        result[mode] = complement(flows[HOG], flows[CF], b.days)
        if mode == "funded":
            require([a + b for a, b in zip(flows[HOG], flows[CF], strict=True)] == b.net, "PAIR_POSTINGS")
    return result


def review(x, prices, spec, year, c, expected, daily):
    b = operate(x, spec, c, first=year)
    m = summary(b, True)
    require(m == expected, "FUNDED_ACCOUNT")
    terms = leg_totals(b.orders)
    require(terms["net"] == m["net"] and terms["overnights"] == m["overnights"], "CARRIES")
    fee = operate(prices, spec, c, first=year)
    tariff = fill_change(b, fee)
    tariff.update(net=fee.metric["net"], breach=fee.metric["breach"], dd=fee.metric["dd"])
    parts = slicing(b, "member")
    annual = slicing(b, "year")
    require(all(annual.get(y, {}).get("net", 0) == v for y, v in m["annual"].items()), "BOOKED_BY_YEAR")
    info = dict(
        overall=terms,
        annual=annual,
        components=parts,
        sides=slicing(b, "side"),
        tariff=tariff,
        without={},
        pair={},
        challenge={},
        same_entries={},
    )
    if spec.group == "pair":
        info["pair"] = interaction(spec, b, daily, parts)
    if len(spec.rules) > 1:
        for p, k, _ in spec.rules:
            separate = operate(x, spec.without(p), c, first=year)
            stats = summary(separate, True)
            v = parts.get(p, {}).get("net", 0)
            bridge = fill_change(b, separate)
            alt = stats["net"] - m["net"] + v
            info["without"][p] = dict(
                net=stats["net"],
                tail=stats["after_both"],
                dd=stats["dd"],
                year=stats["annual"],
                trades=stats["trades"],
                contribution=v,
                substitution=alt,
                actual=v - alt,
                healthy=healthy(stats),
                bridge=bridge,
            )
            require(v - alt == m["net"] - stats["net"] == -bridge["delta"], "SUBSTITUTION")
        require(sum(v["contribution"] for v in info["without"].values()) == m["net"], "ATTRIBUTION")
    if spec.group in ("pair", "grid", "benchmark", "auxiliary"):
        info["omit"] = analyze(x, spec, year, c, m)
    return info


def evaluate(check=False):
    x, _ = build()
    prices = revised_panel(x)
    pace = src.Pacer()
    ledger = read(CASH)
    out = {}
    for year in STARTS:
        z = ledger[str(year)]
        out[str(year)] = {}
        for c in BOTH:
            daily = {k: v[c] for k, v in z["daily"].items()}
            rows = out[str(year)][c] = {}
            for name, spec in SPECS.items():
                rows[name] = review(x, prices, spec, year, c, z["scores"][name][c], daily)
                pace.pace()
            print("Funding, costs, monthly offsets and rotations", year, c, len(rows), flush=True)
    publish(AUDIT, out, check)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    evaluate(arg.parse_args().check)
