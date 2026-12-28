"""Answer the breadth question without selecting the best historical subset."""

from __future__ import annotations

import argparse
from collections import Counter
from math import comb
from statistics import median
import numpy as np

from rotation_rules import HERE, COMMON, PRIMARY, PRODUCTS, NAMES, YEARS, EQUAL, read, require, publish, src, source
from rotation_source import history
from rotation_walk import panel
from rotation_breadth import GROUP, OUT as SCOPE
from rotation_diagnostics import OUT as TESTS
from rotation_eval import RESULT, BOTH
from rotation_exports import Tables, COST, amount, annual, A
from focus_audit import priced
from spread_account import identity

PLAN = read(HERE / "universe-plan.json")
OUT = HERE / "universe.json.gz"
TOTAL = (1 << len(PRODUCTS)) - 1
BIT = {p: 1 << i for i, p in enumerate(PRODUCTS)}
FOCUS = sum(BIT[p] for p in PRIMARY)
require(
    tuple(PLAN["rules"]) == COMMON
    and tuple(PLAN["markets"]) == PRODUCTS
    and TOTAL == 1023
    and set(PLAN["anchor"]) == set(PRIMARY)
    and PLAN["budget"] == EQUAL == 5000
    and PLAN["priority"] == "small",
    "UNIVERSE",
)
SCHEMA = {
    "subsets": "规则 成本 编号 范围 品种数 成交 净额元 日末回撤元 亏损超限 手续费元 滑点元 盈利年数 " + A,
    "sizes": "规则 成本 品种数 组合数 成交笔数中位 净额中位元 净额下四分位元 净额上四分位元 回撤中位元 盈利组合数 超限组合数 全年均正数 十品种胜出数 十品种持平数 重点三品种胜出数 重点三品种持平数",
    "additions": "规则 成本 加入品种 配对数 成交增加 净额增加 净额不变 收益增加且回撤和超限不升 成交变化中位 净额变化中位元 净额变化均值元 回撤变化中位元 原三品种加一笔数变化 原三品种加一净变化元 原三品种加一回撤变化元",
}


def members(index):
    return [p for p in PRODUCTS if BIT[p] & index]


def evaluate(x, key, case, masks=None):
    """Vectorized replication, one calendar at a time. Apply one mark per day, never total future P&L on entry."""
    require(case in BOTH and key in COMMON, "SCENARIO")
    m = np.asarray(list(range(1, TOTAL + 1)) if masks is None else masks, dtype=np.int64)
    require(m.ndim == 1 and min(m) > 0 and max(m) <= TOTAL and len(set(m)) == len(m), "MASKS")
    days = next(iter(x.values())).days
    available = {p for k in m for p in members(int(k))}
    require(all(x[p].days == days for p in available), "SAME_CLOCK")
    n = len(m)
    equity = np.full(n, source.START, dtype=np.int64)
    maximum = equity.copy()
    draw = np.zeros(n, dtype=np.int64)
    busy = draw - 1
    costs = {k: np.zeros(n, dtype=np.int64) for k in ("fee", "slip", "trades", "breach")}
    pending = np.zeros((26, n), dtype=np.int64)
    year_end = equity.copy()
    annuals = {}
    for i, d in enumerate(days):
        free = busy < i
        cap = np.minimum(equity, source.START) // 200
        opportunities = []
        for p in available:
            e = x[p].tables[key][i]
            if e:
                opportunities.append((e["cut"], e["risk"], p))
        for cut, risk, p in sorted(opportunities):
            e = x[p].tables[key][i]
            applies = free & (m & BIT[p] != 0) & (risk <= cap) & (equity >= e["reserve"])
            if not np.any(applies):
                continue
            free[applies] = False
            fill = priced(e, case)
            if isinstance(fill, str):
                continue
            postings = fill["net"]
            last = i + len(postings) - 1
            require(0 < len(postings) <= 26 and days[last] == fill["end"] and days[last][:4] == d[:4], "LIFETIME")
            busy[applies] = last
            for j, pnl in enumerate(postings):
                pending[(i + j) % 26, applies] += pnl
            costs["fee"][applies] += fill["fee"]
            costs["slip"][applies] += fill["slip"]
            costs["trades"][applies] += 1
            costs["breach"][applies] += -sum(postings) > cap[applies]
        slot = pending[i % 26]
        equity += slot
        slot.fill(0)
        maximum = np.maximum(maximum, equity)
        draw = np.maximum(draw, maximum - equity)
        if i + 1 == len(days) or days[i + 1][:4] != d[:4]:
            require(not pending.any(), "HOLD_ACROSS_YEAR")
            annuals[d[:4]] = equity - year_end
            year_end = equity.copy()
    return {
        int(k): dict(
            net=int(equity[t]) - source.START,
            dd=int(draw[t]),
            annual={y: int(v[t]) for y, v in annuals.items()},
            **{name: int(v[t]) for name, v in costs.items()},
        )
        for t, k in enumerate(m)
    }


def rank(rows, k):
    group = [v for mask, v in rows.items() if mask.bit_count() == k]
    expected = comb(len(PRODUCTS), k)
    require(len(group) == expected, "SUBSET_COUNT")
    net = sorted(v["net"] for v in group)

    def beats(t):
        return [sum(u < rows[t]["net"] for u in net), sum(u == rows[t]["net"] for u in net)]

    return dict(
        size=k,
        n=expected,
        median=median(net),
        lower=net[(expected - 1) // 4],
        upper=net[(3 * expected - 1) // 4],
        trades=median(v["trades"] for v in group),
        dd=median(v["dd"] for v in group),
        positive=sum(v > 0 for v in net),
        breached=sum(v["breach"] > 0 for v in group),
        green=sum(min(v["annual"].values()) > 0 for v in group),
        full=beats(TOTAL),
        focus=beats(FOCUS),
    )


def increment(a, b):
    return {field: b[field] - a[field] for field in ("trades", "net", "dd", "breach")}


def adding(rows, p):
    flag = BIT[p]
    delta = [increment(v, rows[i | flag]) for i, v in rows.items() if not i & flag]
    require(len(delta) == 511, "MATCHED_SCOPE")
    return dict(
        n=len(delta),
        more=sum(q["trades"] > 0 for q in delta),
        better=sum(q["net"] > 0 for q in delta),
        equal=sum(q["net"] == 0 for q in delta),
        efficient=sum(q["net"] > 0 and q["dd"] <= 0 and q["breach"] <= 0 for q in delta),
        count=median(q["trades"] for q in delta),
        net=median(q["net"] for q in delta),
        avg=round(sum(q["net"] for q in delta) / len(delta), 2),
        dd=median(q["dd"] for q in delta),
        anchor=increment(rows[FOCUS], rows[FOCUS | flag]) if not flag & FOCUS else None,
    )


def reconcile(rows, key, c, original, pooled, omitted):
    def check(mask, ref, fields):
        require(all(rows[mask][f] == ref[f] for f in fields), "SUBSET_REPLAY")

    fields = "net trades dd fee slip breach annual".split()
    for p, b in BIT.items():
        check(b, original[p][identity(key, EQUAL)]["metrics"][c], fields)
        check(TOTAL - b, omitted[key][c][p], ("net", "trades", "dd", "breach"))
    for g, group in GROUP.items():
        check(sum(BIT[p] for p in group), pooled[key]["small"][g]["metrics"][c], fields)
    require(
        all(
            sum(v["annual"].values()) == v["net"] and tuple(v["annual"]) == tuple(map(str, YEARS))
            for v in rows.values()
        ),
        "TIME_SUM",
    )


def fill(t, rows, key, c, stats, adds):
    for mask, m in rows.items():
        t.put(
            "subsets",
            key,
            COST[c],
            mask,
            " ".join(NAMES[p] for p in members(mask)),
            mask.bit_count(),
            m["trades"],
            amount(m["net"]),
            amount(m["dd"]),
            m["breach"],
            amount(m["fee"]),
            amount(m["slip"]),
            sum(u > 0 for u in m["annual"].values()),
            *annual(m["annual"]),
        )
    for r in stats:
        t.put(
            "sizes",
            key,
            COST[c],
            r["size"],
            r["n"],
            r["trades"],
            *(amount(r[f]) for f in ("median", "lower", "upper", "dd")),
            r["positive"],
            r["breached"],
            r["green"],
            *r["full"],
            *r["focus"],
        )
    for p, r in adds.items():
        ref = r["anchor"]
        extras = [ref["trades"], amount(ref["net"]), amount(ref["dd"])] if ref else ["", "", ""]
        t.put(
            "additions",
            key,
            COST[c],
            NAMES[p],
            r["n"],
            r["more"],
            r["better"],
            r["equal"],
            r["efficient"],
            r["count"],
            amount(r["net"]),
            amount(r["avg"]),
            amount(r["dd"]),
            *extras,
        )


def run(check=False):
    data = history()
    x = {p: panel(data, p) for p in PRODUCTS}
    t = Tables(SCHEMA)
    original = read(RESULT)["products"]
    pooled = read(SCOPE)["pooled"]
    omitted = read(TESTS)["omission"]
    result = {}
    pace = src.Pacer()
    for key in COMMON:
        result[key] = {}
        for c in BOTH:
            rows = evaluate(x, key, c)
            reconcile(rows, key, c, original, pooled, omitted)
            stats = [rank(rows, k) for k in range(1, 11)]
            adds = {p: adding(rows, p) for p in PRODUCTS}
            fill(t, rows, key, c, stats, adds)
            result[key][c] = dict(sizes=stats, adds=adds)
            pace.pace()
    require(t.counts == Counter(subsets=12276, additions=120, sizes=120), "CENSUS")
    for k, f in t.buffers.items():
        publish(HERE / (k + ".csv"), f.getvalue().encode("utf-8-sig"), check)
    publish(OUT, dict(results=result, counts=t.counts), check)
    print("breadth", dict(t.counts), "paired additions", t.counts["additions"] * 511)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
