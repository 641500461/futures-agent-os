"""Ex-post envelope of measured delays, direct FN21 vs FN22 and fixed cash concentration.

The least favorable delay by opportunity uses hindsight. Never expose this as a strategy or alter the ranking.
"""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import product
from hp_rules import HERE, BOTH, FIRST, TRIAL, DAYS, read, require, publish, src
from hp_eval import CASH, PERIOD
from hp_book import build, schedule, run, operate, view, stats
from hp_open_source import archive, CLOCKS
from hp_slippage import modified, TABLE as GRID, study
from hp_compare import timing
from hp_blocks import partition
from hp_windows import RAW
from quality_book import settle
from next_increment import paired
from slow_output import read_rows
from protect_labels import content

PLAN = read(HERE / "stability-plan.json")
LIMIT = HERE / "adverse-delay.csv"
YEARS = HERE / "adverse-years.csv"
CHANGES = HERE / "adverse-exits.csv"
WINNERS = HERE / "winner-sensitivity.csv"
PAIR = HERE / "night-pair.json"
require(
    PLAN["names"] == list(CLOCKS)
    and list(BOTH) == PLAN["cases"]
    and PLAN["restarts"] == list(PERIOD)
    and not PLAN["weekly_change"]
    and not PLAN["promotion_eligible"],
    "LIMITS",
)


def bound(t, data, k, c):
    variants = {n: modified(t, data, k, n) for n in CLOCKS[k][2]}
    w = view(t, [k])
    w.paths = {}
    w.results = {}
    outcomes = {}
    for s in w.slots:
        if (s.i, k) not in data:
            w.paths[s.key] = t.paths[s.key]
            continue
        cash = {n: settle(m, s, c, 1)[1].net for n, m in variants.items()}
        choice = min(cash, key=cash.get)
        w.paths[s.key] = variants[choice].paths[s.key]
        outcomes[DAYS[s.i]] = dict(worst_lag=choice, best_net=max(cash.values()), worst_net=cash[choice])
    return w, outcomes


def cost_test(t, a, data, k, y, c, uniform):
    w, hits = bound(t, data, k, c)
    actual = run(a, k, c, y)
    new = operate(w, c, y, check=True)
    row, years, changes = study(actual, new, dict(account=k, restart=y, cost=c, lag=max(CLOCKS[k][2])))
    for v in [row, *years, *changes]:
        del v["lag"]
    require(not row["released"] and not row["lost"] and row["matched"] == row["originally_timed"], "FIXED")
    for v in changes:
        v.update(hits[v["trade_day"]])
        require(v["change"] <= 0 and v["net"] == v["worst_net"] and v["action"] in ("scheduled", "stop"), "HINDSIGHT")
    entries = [v for v in uniform if v["restart"] == y and v["account"] == k and v["cost"] == c]
    require(len(entries) == len(CLOCKS[k][2]) and all(v["released"] == v["lost"] == 0 for v in entries), "GRID")
    row["worst_fixed"] = min(v["net"] for v in entries)
    require(
        row["net"] <= row["worst_fixed"] <= row["prior_net"] and row["change"] == sum(d["change"] for d in changes),
        "UPPER",
    )
    row["worst_extra_each_side"] = min(v["all_sides_tick"] for v in years)
    return row, years, changes


def comparison(a, y, c, windows):
    before = run(a, "FN22", c, y)
    after = run(a, "FN21", c, y)
    left, right = stats(before), stats(after)
    increment = right["net"] - left["net"]
    fixed = timing(a["FN21", False], before, c, "FN21")
    same = {o.signal.i for o in before.orders} & {o.signal.i for o in after.orders}
    year = {k: v - left["annual"][k] for k, v in right["annual"].items()}
    series = [windows[k]["ledger"][c] for k in ("FN22", "FN21")]
    by = paired(*(v[FIRST[y] :] for v in series))
    intervals = partition(*series, FIRST[y])
    moves = Counter()
    rows = {}
    for sign, b in ((-1, before), (1, after)):
        for o in b.orders:
            v = rows.setdefault(DAYS[o.signal.i], dict(contract=o.signal.month, early=0, late=0))
            v["early" if sign == 1 else "late"] = o.priced.net
            moves[DAYS[o.signal.i]] += sign * o.priced.net
    require(sum(year.values()) == sum(moves.values()) == increment, "DELTA")
    return dict(
        earlier="FN21",
        later="FN22",
        net=increment,
        shared=len(same),
        matched=fixed["total"],
        queue=increment - fixed["total"],
        by_year=year,
        positive=sum(v > 0 for v in year.values()),
        outside_year=increment - max(0, *year.values()),
        outside_event=increment - max(0, *moves.values()),
        better=sum(v > 0 for v in moves.values()),
        worse=sum(v < 0 for v in moves.values()),
        tied=sum(v == 0 for v in moves.values()),
        changes=rows,
        windows=by,
        disjoint=intervals,
    )


def isolate(a, k, y, c, reference):
    b = run(a, k, c, y)
    m = stats(b)
    require(m["net"] == reference["net"] and m["trades"] == reference["trades"], "SAME_BOOK")
    out = dict(account=k, restart=y, cost=c, trades=m["trades"], net=m["net"])
    for shock in (0, 1):
        amounts = [o.priced.net - shock * (o.signal.tick + o.leg.costs[0][5]) * o.quantity for o in b.orders]
        winners = sorted([n for n in amounts if n > 0], reverse=True)
        total = sum(amounts)
        tag = "extra_" if shock else ""
        for n in (1, 2, 3):
            out[tag + "ex" + str(n)] = total - sum(winners[:n])
        require(total == reference["extra_tick_fixed" if shock else "net"], "NONNEGATIVE_COSTS")
    require(out["ex1"] == m["ex1"] and out["ex3"] == m["ex3"], "EXACT")
    return out


def evaluate(check=False):
    t = build()
    a = schedule(t)
    data = archive()
    cases = read_rows(GRID)
    raw = read(RAW)
    ref = read(CASH)["accounts"]
    pace = src.Pacer()
    rows, years, changes, loss = [], [], [], []
    pairs = {}
    for y, c in product(PERIOD, BOTH):
        for k in CLOCKS:
            r, z, v = cost_test(t, a, data, k, y, c, cases)
            rows.append(r)
            years.extend(z)
            changes.extend(v)
        pairs.setdefault(str(y), {})[c] = comparison(a, y, c, raw)
        for k in TRIAL:
            loss.append(isolate(a, k, y, c, ref[k][PERIOD[y]][c]))
        pace.pace()
    require((len(rows), len(years), len(loss)) == (18, 72, 306), "CENSUS")
    for f, v in ((LIMIT, rows), (YEARS, years), (CHANGES, changes), (WINNERS, loss)):
        publish(f, content(v), check)
    publish(PAIR, pairs, check)
    print("Adverse delay ledgers, years, exits, concentration", len(rows), len(years), len(changes), len(loss))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--verify", action="store_true")
    evaluate(p.parse_args().verify)
