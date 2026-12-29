"""Re-enumerate whole lots and cash; prefix selection is descriptive on previously viewed market history."""

from __future__ import annotations
import argparse
from collections import Counter
from itertools import accumulate
from comp_rules import (
    HERE,
    DAYS,
    YEARS,
    FIRST,
    STARTS,
    BOTH,
    START,
    PP,
    HOG,
    LATE,
    PRIMARY,
    ANCHOR,
    SPECS,
    src,
    read,
    publish,
    require,
)
from comp_eval import POOL, CASH
from comp_book import build, view, operate, Agenda, MODES
from quality_reference import replay, stats, better
from protect_labels import content

PLAN = read(HERE / "sequence.json")
REF = HERE / "funding.json.gz"
WALK = HERE / "selection.json.gz"
COSTS = (*BOTH, "combined")
HOLD = PLAN["test"]
BASES = tuple(PLAN["controls"])
require(
    PLAN["profiles"] == POOL
    and PLAN["fallback"] == PRIMARY
    and BASES == (PRIMARY, ANCHOR)
    and HOLD == list(YEARS[2:])
    and PLAN["training"] == list(YEARS[:2])
    and not PLAN["promotion_eligible"],
    "PREFIX_RULE",
)


def same(fills, b):
    require(len(fills) == len(b.orders), "ORDER_COUNT")
    for t, o in zip(fills, b.orders, strict=True):
        require(
            (t.s, t.n, t.risk, t.held, t.stop, t.margin, t.pnl, t.fee, t.slip)
            == (
                o.signal,
                o.quantity,
                o.risk,
                o.reserve,
                o.signal.i + o.end - o.begin,
                o.leg.margin,
                o.priced.net,
                o.priced.fee_in + o.priced.fee_out,
                o.priced.slip_in + o.priced.slip_out,
            ),
            "ORDER",
        )
        require(t.n == 1 or t.s.p == PP, "SIZE")


def summarize(net, orders, first, last):
    h = stats(net, orders, first, last)
    rows = [t for t in orders if FIRST[first] <= t.s.i < FIRST.get(last + 1, len(DAYS))]
    require(all(t.stop < FIRST.get(last + 1, len(DAYS)) for t in rows), "FUTURE_CASH")
    h["late_net"] = sum(t.pnl for t in rows if t.s.k in LATE)
    h["hs"] = [[t.s.i, t.s.month, t.s.side, t.stop, t.n, t.pnl, t.risk, t.held] for t in rows if t.s.p == HOG]
    return h


def eligible(prior, candidate):
    return (
        prior["positive"] > 0
        and prior["negative"] > 0
        and candidate["negative"] > 0
        and better(candidate, prior)
        and all(h in candidate["hs"] for h in prior["hs"])
    )


def ranking(files):
    names = [n for n in POOL if all(eligible(files[r][c], files[n][c]) for c in BOTH for r in BASES)]
    return sorted(names, key=lambda n: (-files[n]["stress"]["net"], n))


def sequence(t, training):
    ranks = {y: ranking(rows) for y, rows in training.items()}
    picks = {y: (z[0] if z else PRIMARY) for y, z in ranks.items()}
    out = {}
    for key in ("roll", *BASES):
        chosen = picks if key == "roll" else {y: key for y in picks}
        slots = tuple(s for y, n in chosen.items() for s in view(t, n).slots if int(DAYS[s.i][:4]) == y)
        agenda = Agenda(t, slots, False)
        plan = {y: MODES[n] for y, n in chosen.items()}
        rows = {}
        for c in COSTS:
            net, fills, limits = replay(agenda, plan, c)
            m = summarize(net, fills, HOLD[0], HOLD[-1])
            rows[c] = dict(**m, **limits)
            if key != "roll":
                b = operate(t, key, c, HOLD[0])
                require(net[FIRST[HOLD[0]] :] == b.net, "SEQUENCE_LEDGER")
                same(fills, b)
        out[key] = dict(picks={str(k): v for k, v in chosen.items()}, cases=rows)
    return dict(
        training={str(k): v for k, v in training.items()}, ranking={str(k): v for k, v in ranks.items()}, out=out
    )


def evaluate(check=False):
    t = build()
    pace = src.Pacer()
    data = read(CASH)
    results = {}
    counts = Counter()
    training = {y: {} for y in HOLD}
    table = []
    for y in STARTS:
        obs = data[str(y)]
        branch = results[str(y)] = {}
        for n in SPECS:
            choices = {a: MODES[n] for a in YEARS if a >= y}
            group = branch[n] = {}
            for c in COSTS:
                v = view(t, n)
                net, fills, limits = replay(v, choices, c)
                b = operate(t, n, c, y)
                same(fills, b)
                basic = summarize(net, fills, y, YEARS[-1])
                target = obs["scores"][n][c]
                require(net[FIRST[y] :] == b.net and basic["late_net"] == target["late"]["net"], "DAILY_REPLICA")
                if c in BOTH:
                    require(b.net == obs["daily"][n][c]["net"], "PAIRED")
                row = group[c] = dict(standard={**basic, **limits})
                for k, z in row["standard"].items():
                    if k in target:
                        require(z == target[k], "MATCH_" + k)
                counts.update(ledgers=1, dates=len(b.days), trades=len(fills))
                if c not in BOTH:
                    continue
                if n in POOL and y == YEARS[0]:
                    for year in HOLD:
                        training[year].setdefault(n, {})[c] = summarize(net, fills, y, year - 1)
                for code, rate, tariff in (("tariff", 2, True), ("x15", 3, False), ("x20", 4, False)):
                    d, z, info = replay(v, choices, c, margin=rate, tariff=tariff)
                    row[code] = {**summarize(d, z, y, YEARS[-1]), **info}
                    counts.update(what_if=1)
                table.append(
                    dict(
                        profile=n,
                        year=y,
                        cost=c,
                        net=basic["net"],
                        margin=limits["peak_margin_bound"],
                        risk=limits["peak_risk"],
                        floor_minus_twice=min(accumulate(net, initial=START)) - 2 * limits["peak_margin_bound"],
                        more_tick=basic["plus_tick"],
                        tariff=row["tariff"]["net"],
                        half_more=row["x15"]["net"],
                        twice=row["x20"]["net"],
                        shortfall=row["x20"]["margin_days"],
                    )
                )
            pace.pace()
        print("Reference", y, dict(counts), flush=True)
    result = sequence(t, training)
    print("Selected on prior years", result["out"]["roll"]["picks"], flush=True)
    publish(REF, dict(counts=counts, results=results), check)
    publish(HERE / "funding.csv", content(table), check)
    publish(WALK, result, check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
