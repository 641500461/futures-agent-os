"""All subset edges and all small omissions. Reopen the schedule only after an unfilled order day."""

from __future__ import annotations

from collections import Counter
from itertools import combinations
from math import factorial
from types import SimpleNamespace
import argparse

from comp_rules import HERE, PRODUCTS, PRIMARY, ANCHOR, HOG, STARTS, START, src, require, read, publish, prior
from comp_book import Agenda, new_panel
from comp_contribution import OUT as FIXED, curve, booked
from quality_book import operate
from protect_diagnostics import fill_change
from protect_labels import content

PLAN = read(HERE / "margins.json")
OUT = HERE / "margins.json.gz"
NAMES = tuple(PLAN["profiles"])
COSTS = tuple(PLAN["scenarios"])
N = len(PRODUCTS)
SCALE = factorial(N)
ALL = 2**N - 1
require(
    NAMES == (PRIMARY, ANCHOR)
    and PLAN["products"] == list(PRODUCTS)
    and PLAN["groups"] == ALL + 1
    and PLAN["orderings"] == SCALE
    and PLAN["periods"] == list(STARTS)
    and not PLAN["promotion_eligible"],
    "SUBSETS",
)


def selected(mask):
    return [p for j, p in enumerate(PRODUCTS) if mask & (1 << j)]


def subsets(t, name, y, c, reference):
    books = {}
    outcomes = []
    for mask in range(ALL + 1):
        included = selected(mask)
        v = Agenda(t, tuple(s for s in t.signals if s.p in included), False)
        b = books[mask] = operate(v, name, c, y)
        require(all(row.signal.p in included for row in b.orders), "MASK")
        summary = curve(b.days, b.net)
        outcomes.append(dict(mask=mask, products=included, trades=len(b.orders), net=summary["net"], dd=summary["dd"]))
    main = books[ALL]
    require(not books[0].orders and outcomes[0]["net"] == outcomes[0]["dd"] == 0, "ORIGIN")
    rows = []
    parts = {}
    for j, p in enumerate(PRODUCTS):
        bit = 1 << j
        values = []
        for mask in range(ALL + 1):
            if mask & bit:
                continue
            a, d = outcomes[mask], outcomes[mask | bit]
            left, right = books[mask], books[mask | bit]
            s = mask.bit_count()
            count = factorial(s) * factorial(N - 1 - s)
            own = sum(z.priced.net for z in booked(right, p))
            impact = d["net"] - a["net"]
            line = dict(
                asset=p,
                mask=mask,
                before="+".join(a["products"]) or "empty",
                permutations=count,
                trades=d["trades"] - a["trades"],
                standalone_in_combination=own,
                others_change=impact - own,
                net=impact,
                dd=d["dd"] - a["dd"],
            )
            require(impact == right.cash - left.cash, "DIFFERENCE")
            rows.append(line)
            values.append(line)
        require(len(values) == 2 ** (N - 1) and sum(r["permutations"] for r in values) == SCALE, "ALL_ORDERS")
        parts[p] = {}
        for key in ("net", "dd"):
            numbers = [r[key] for r in values]
            total = sum(r[key] * r["permutations"] for r in values)
            parts[p][key] = dict(
                min=min(numbers),
                max=max(numbers),
                positive=sum(v > 0 for v in numbers),
                negative=sum(v < 0 for v in numbers),
                zero=numbers.count(0),
                numerator=total,
                mean=round(total / SCALE, 4),
                alone=numbers[0],
                added_last=numbers[-1],
            )
        if reference:
            z = reference["products"][p]
            require(
                parts[p]["net"]["added_last"] == z["increment"]
                and parts[p]["dd"]["added_last"] == reference["main"]["dd"] - z["scenarios"]["rescheduled"]["dd"],
                "MARGINAL",
            )
    for key in ("net", "dd"):
        require(sum(v[key]["numerator"] for v in parts.values()) == SCALE * outcomes[ALL][key], "EFFICIENCY")
    drop = curve(main.days, main.net)
    changes = []
    for o in main.orders:
        low, high = max(drop["lo"], o.begin), min(drop["hi"], o.end + 1)
        if low >= high:
            continue
        value = sum(o.priced.pnl[low - o.begin : high - o.begin])
        changes.append(
            dict(
                begin=main.days[o.begin],
                finish=main.days[o.end],
                asset=o.signal.p,
                net=o.priced.net,
                first=main.days[low],
                last=main.days[high - 1],
                mark=value,
            )
        )
    require(sum(z["mark"] for z in changes) == -drop["dd"], "DRAWDOWN_COMPONENTS")
    return dict(values=outcomes, parts=parts, edges=rows, drawdown=changes)


def omissions(a, name, y, pace):
    b = operate(a, name, "stress", y)
    trades = booked(b, HOG)
    require(len(trades) == (17 if y == 2021 else 12), "ORIGINAL_HOG")
    rows = []
    for k in (1, 2, 3):
        for i, group in enumerate(combinations(trades, k)):
            blocked = {h.signal.key for h in group}
            # Keep all scheduled terms. Mark only the selected attempts unfillable,
            # leaving that day's reservation intact if those orders are attempted.
            v = SimpleNamespace(
                terms=a.terms,
                agenda=a.agenda,
                paths={**a.paths, **{key: {"base": "empty"} for key in blocked}},
                results={k: v for k, v in a.results.items() if k[0] not in blocked and k[1] == "stress"},
            )
            fresh = operate(v, name, "stress", y)
            delta = fill_change(b, fresh)
            original = sum(h.priced.net for h in group)
            require(not any(t.signal.key in blocked for t in fresh.orders), "SKIPPED")
            dd = curve(fresh.days, fresh.net)["dd"]
            if k == 1:
                only = operate(a, name, "stress", y, omit=next(iter(blocked)))
                require(fresh.net == only.net and fresh.orders == only.orders, "SINGLE_OMISSION")
            rows.append(
                dict(
                    missing=k,
                    dates="+".join(b.days[h.begin] for h in group),
                    omitted=original,
                    impact=delta["delta"],
                    replacements=delta["delta"] + original,
                    net=fresh.cash - START,
                    dd=dd,
                    count=len(fresh.orders),
                    hog=len(booked(fresh, HOG)),
                )
            )
            if pace and i % 32 == 0:
                pace.pace()
    summary = {}
    for k in (1, 2, 3):
        block = [r for r in rows if r["missing"] == k]
        summary[str(k)] = dict(
            n=len(block),
            worst=min(block, key=lambda r: r["net"]),
            best=max(block, key=lambda r: r["net"]),
            largest_dd=max(block, key=lambda r: r["dd"]),
            negative=sum(r["net"] < 0 for r in block),
        )
    return dict(rows=rows, summary=summary)


def evaluate(check=False):
    pace = src.Pacer()
    a = prior.build()
    t = new_panel(a)
    data = read(FIXED)
    obs = {}
    absent = {}
    edges = []
    misses = []
    moves = []
    counts = Counter()
    for name in NAMES:
        for y in STARTS:
            for c in COSTS:
                key = f"{name}/{y}/{c}"
                out = obs[key] = subsets(t, name, y, c, data.get(key))
                edges.extend(dict(profile=name, start=y, cost=c, **row) for row in out["edges"])
                moves.extend(dict(profile=name, start=y, cost=c, **row) for row in out["drawdown"])
                counts.update(books=len(out["values"]), edges=len(out["edges"]))
                pace.pace()
            few = absent[f"{name}/{y}"] = omissions(a, name, y, pace)
            counts.update(missed=len(few["rows"]))
            misses.extend(dict(profile=name, start=y, **row) for row in few["rows"])
            print(name, y, dict(counts), flush=True)
    publish(OUT, dict(subsets=obs, missed=absent, counts=counts), check)
    for key, rows in (("edges", edges), ("drawdown", moves), ("misses", misses)):
        publish(HERE / (key + ".csv"), content(rows), check)
    print("Hog increments", obs[f"{PRIMARY}/2021/stress"]["parts"][HOG])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
