"""Expense and calendar controls. No change to the registered gates, nominees or source paths."""

from __future__ import annotations

import argparse
from collections import defaultdict, Counter
from functools import lru_cache

from focus_rules import HERE, HOG, PP, CU, PRODUCTS, ANCHOR, YEARS, prior, read, require, src, publish
from focus_eval import BOTH, POST, RESULT
from focus_walk import load_until, panel, Panel
from medium_source import outpath
from spread_account import WALK, operate, identity
from spread_eval import validate_book

PLAN = read(HERE / "sensitivity.json")
OUTPUT = HERE / "sensitivity.json.gz"


def charge(p, date, same, opening, fee):
    if p == HOG:
        if date < "2023-05-24":
            return fee * (2 if same else 1)
        return fee if same else (fee + 1) // 2
    if p == CU and not opening and same and "2021-03-02" <= date < "2021-05-18":
        return (fee + 1) // 2
    require(p in PRODUCTS, "PRODUCT")
    return fee


def adjusted(p, d, e):
    if not e:
        return e
    path = e["paths"]["base"]
    if isinstance(path, str):
        return e
    require(e["products"] == [p] and len(path["costs"]) == 1, "ONE_LOT")
    end = path["through"]
    fees = list(path["costs"][0])
    for j in range(4):
        op = j % 2 == 0
        fees[j] = charge(p, d if op else end, d == end, op, fees[j])
    # Stress has the same posting path. The original proposal and frozen adverse reserve remain intact.
    return {**e, "paths": {"base": dict(path, costs=[fees])}}


def cost_effect(p, book, other, case):
    fixed = 0
    changed = 0
    for t in book.orders:
        before = t.priced.fee_in + t.priced.fee_out
        d, u = book.days[t.begin], book.days[t.end]
        multiplier = 2 if case == "stress" else 1
        after = sum(
            charge(p, day, d == u, op, fee // multiplier) * multiplier
            for day, op, fee in [(d, True, t.priced.fee_in), (u, False, t.priced.fee_out)]
        )
        fixed += before - after
        changed += int(before != after)
    delta = other.cash - book.cash
    left = {(t.key, t.begin) for t in book.orders}
    right = {(t.key, t.begin) for t in other.orders}
    require(left != right or fixed == delta, "TARIFF_POSTING")
    if p == PP:
        require(left == right and changed == delta == 0, "POLYMER_FEES")
    return dict(
        original=book.metric["net"],
        altered=other.metric["net"],
        delta=delta,
        fixed=fixed,
        changed=changed,
        balance=delta - fixed,
        added=len(right - left),
        removed=len(left - right),
        trades=len(other.orders),
        ex3=other.metric["ex3"],
        breaches=other.metric["breach"],
        dd=other.metric["dd"],
    )


def fee_control(x, p, group, pace):
    dated = Panel(
        x.days, {k: tuple(adjusted(p, d, e) for d, e in zip(x.days, rows, strict=True)) for k, rows in x.tables.items()}
    )
    outcomes = {}
    for tag, v in group["accounts"].items():
        if tag == WALK:
            choices = {y: None for y in POST}
            for y in POST:
                pick = group["choices"][str(y)]["picked"]
                if pick:
                    k, raw = pick.split("-")
                    choices[y] = (k, int(raw))
            args = dict(policy=choices)
        else:
            args = dict(key=v["key"], tier=v["tier"])
        out = {}
        for case in BOTH:
            a = operate(x, case, **args)
            b = operate(dated, case, **args)
            validate_book(a, case)
            validate_book(b, case)
            require(a.metric["net"] == v["metrics"][case]["net"] and not b.incomplete, "COST_CONTROL")
            out[case] = cost_effect(p, a, b, case)
        outcomes[tag] = out
        if pace:
            pace.pace()
    return outcomes


@lru_cache(maxsize=5)
def monthly_inputs(y):
    """Use only completed years. The first DCE.lh January has no complete history."""
    require(y in YEARS[:-1], "CALENDAR_REFERENCE")
    data = read(outpath(y))
    observed = defaultdict(list)
    labels = prior.dates()[1][HOG]
    series = data["series"][HOG]
    require(data["year"] == y and [q[0] for q in series] == [d for d in labels if int(d[:4]) == y], "MONTH_DATES")
    for d, s, ret, _, _ in series:
        require(prior.lots(HOG, d)[0] == s and d[:4] == str(y), "OLD_MONTH")
        observed[int(d[5:7])].append(ret)
    require(set(observed) == set(range(1, 13)), "MONTH_COVERAGE")
    return {m: (sum(seq) if all(type(v) is int for v in seq) else None) for m, seq in observed.items()}


def calendar_signs(year, obtain=monthly_inputs):
    require(year in POST, "PREDICT_YEAR")
    earlier = {t: obtain(t) for t in YEARS if t < year}
    out = {}
    for month in range(1, 13):
        history = {str(y): v[month] for y, v in earlier.items() if v[month] is not None}
        votes = [
            s for s in (-1, 1) if len(history) >= 2 and 3 * sum(s * r > 0 for r in history.values()) >= 2 * len(history)
        ]
        require(len(votes) <= 1, "VOTE")
        out[f"{year}-{month:02}"] = dict(
            observations=len(history),
            up=sum(v > 0 for v in history.values()),
            down=sum(v < 0 for v in history.values()),
            direction=votes[0] if votes else 0,
        )
    return out


def seasonal(x, market):
    key, tier = ANCHOR[HOG]
    signs = {k: v for y in POST for k, v in calendar_signs(y).items()}
    tags = []
    totals = Counter()
    for d, e in zip(x.days, x.tables[key], strict=True):
        if d[:7] not in signs or not e:
            tags.append(None)
            continue
        s = signs[d[:7]]["direction"]
        tag = "unclear" if not s else "agree" if e["side"] == s else "oppose"
        tags.append(tag)
        totals[tag] += 1
    metrics = {}
    for tag in ("all", "agree", "oppose", "unclear"):
        trials = tuple(
            e if not e or tag == "all" or k == tag else False for e, k in zip(x.tables[key], tags, strict=True)
        )
        data = Panel(x.days, {key: trials})
        choices = {y: (key, tier) for y in POST}
        metrics[tag] = {}
        for c in BOTH:
            b = operate(data, c, policy=choices)
            validate_book(b, c)
            require(b.signals == (sum(totals.values()) if tag == "all" else totals[tag]), "PARTITION")
            stats = b.metric
            record = {
                k: stats[k] for k in ("annual", "net", "trades", "ex3", "dd", "breach", "factor", "winrate", "long")
            }
            if tag == "all":
                check = market["accounts"][identity(key, tier)]["recent"][c]
                require(all(v == check[k] for k, v in record.items()), "SEASONAL_REFERENCE")
            metrics[tag][c] = dict(record, signals=b.signals)
    return dict(seasons=signs, scenarios=metrics)


def run(check=False):
    data = load_until(YEARS[-1] + 1)
    scores = read(RESULT)["products"]
    pace = src.Pacer()
    require(all(s[-2:] in ("01", "05", "09") for s, _ in prior.dates()[1][PP].values()), "OTHER_DELIVERIES")
    months = seasonal(panel(data, HOG), scores[HOG])
    fees = {p: fee_control(panel(data, p), p, scores[p], pace) for p in PRODUCTS}
    publish(OUTPUT, dict(calendar=months, tariffs=fees), check)
    print("fee tests", sum(map(len, fees.values())) * len(BOTH), "seasonal months", len(months["seasons"]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
