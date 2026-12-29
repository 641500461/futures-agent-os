"""Decompose a common delay shock into five conditional market effects, including slot displacement."""

from __future__ import annotations
from collections import Counter
from copy import copy
from fractions import Fraction
from itertools import groupby
from math import factorial
import argparse

from quality_rules import HERE, DAYS, START, STARTS, PRODUCTS, NAMES, build, publish, read, require, src, ss, CU
from quality_book import operate
from quality_eval import CASH
from quality_windows import SIZE, COUNT
from quality_stress import OUT as STRESS, marked
from protect_labels import content

PLAN = read(HERE / "timing.json")
NAMES_IN_STUDY = PLAN["accounts"]
SHIFTS = PLAN["shifts"]
MASKS = PLAN["subsets"]
EVERY = MASKS - 1
require(MASKS == 2 ** len(PRODUCTS) == 32, "FULL_GRID")
OUT = HERE / "timing.json.gz"


def dates(values):
    """Adjacency of rolling starts, common dates and max count of mutually disjoint losing windows."""
    negative = [i for i, v in enumerate(values) if v < 0]
    clusters = []
    last = -SIZE
    separate = []
    for i in negative:
        if i - last >= SIZE:
            separate.append(i)
            last = i
    for _, seq in groupby(enumerate(negative), key=lambda t: t[1] - t[0]):
        block = [row[1] for row in seq]
        a, b = block[0], block[-1]
        clusters.append(
            dict(
                start=DAYS[a],
                last=DAYS[b],
                size=len(block),
                through=DAYS[b + SIZE - 1],
                overlap=[DAYS[b], DAYS[a + SIZE - 1]] if b - a < SIZE else [],
            )
        )
    common = (
        [DAYS[negative[-1]], DAYS[negative[0] + SIZE - 1]] if negative and negative[-1] - negative[0] < SIZE else []
    )
    return dict(clusters=clusters, separate=[DAYS[i] for i in separate], common=common, negative=len(negative))


def contributions(values):
    """Exact average marginal change over the 120 orderings. No rounded intermediate sums."""
    n = len(PRODUCTS)
    require(len(values) == 1 << n, "SUBSETS")
    total = values[-1] - values[0]
    out = {}
    terms = []
    for j, p in enumerate(PRODUCTS):
        bit = 1 << j
        num = 0
        for mask, v in enumerate(values):
            if mask & bit:
                continue
            k = mask.bit_count()
            num += (values[mask | bit] - v) * factorial(k) * factorial(n - 1 - k)
        mean = Fraction(num, factorial(n))
        terms.append(mean)
        out[p] = dict(
            solo=values[bit] - values[0],
            restored=values[-1 - bit] - values[-1],
            average=round(float(mean), 6),
            exact=[mean.numerator, mean.denominator],
        )
    require(sum(terms) == total, "EFFICIENCY")
    return dict(off=values[0], on=values[-1], total=total, effects=out)


def delayed(x, path, mask):
    """Keep fixed cost assumptions. The allocator cannot access the substituted downstream execution paths."""
    z = copy(x)
    z.results = {}
    members = {p for j, p in enumerate(PRODUCTS) if (1 << j) & mask}
    z.paths = {k: {"base": paths[path if k[1] in members else "base"]} for k, paths in x.paths.items() if k in x.terms}
    return z


def items(b, short):
    result = {}
    for t in b.orders:
        s = t.signal
        at_end = short and t.end >= SIZE
        if at_end:
            tick = ss.grid(s.p, b.days[-1]) * ss.costs(s.p)[0].mult
            fee = t.priced.fee_in * (2 if s.p == CU else 1) + (3 * t.quantity - 1) * tick
            net = sum(t.priced.pnl[: SIZE - t.begin]) - fee
        else:
            net = t.priced.net
        result[s.key] = dict(
            contract=s.month,
            start=ss.stamp(t.leg.start),
            exit="持仓盯市" if at_end else ss.stamp(t.leg.end),
            quantity=t.quantity,
            net=net,
        )
    require(
        sum(t["net"] for t in result.values()) == (marked(b, b.days[-1]) if short else b.cash - START), "CONTRIBUTIONS"
    )
    return result


def compare(x, z, n, case, scope, lo, details, other=None):
    args = {"span": (lo, lo + SIZE), "audit": False} if lo is not None else {"first": int(scope)}
    first = operate(x, n, "stress", **args)
    second = operate(z, other or n, "stress", **args)
    left = items(first, lo is not None)
    right = items(second, lo is not None)
    agg = Counter()
    counts = Counter()
    seq = []
    for k in sorted(left.keys() | right.keys()):
        i, p, rule = k
        a = left.get(k, {})
        b = right.get(k, {})
        code = "共同" if a and b else ("失去" if a else "新增")
        dif = b.get("net", 0) - a.get("net", 0)
        if a and b:
            require(a["contract"] == b["contract"], "CONTRACT")
        agg[p] += dif
        counts[code] += 1
        seq.append((dif, i, p, code))
        details.append(
            {
                "账户": n,
                "延迟情景": case,
                "范围": scope,
                "首日": first.days[0],
                "末日": first.days[-1],
                "入场交易日": DAYS[i],
                "品种": NAMES[p],
                "合约": (a or b)["contract"],
                "规则": rule,
                "变化": code,
                "准时入场": a.get("start"),
                "准时退出": a.get("exit"),
                "原手数": a.get("quantity", 0),
                "推迟入场": b.get("start"),
                "推迟退出": b.get("exit"),
                "新手数": b.get("quantity", 0),
                "原净元": f"{a.get('net', 0) / 100:.2f}",
                "新净元": f"{b.get('net', 0) / 100:.2f}",
                "差额元": f"{dif / 100:.2f}",
            }
        )
    return dict(
        by_product=dict(agg),
        total=sum(agg.values()),
        counts=dict(counts),
        bad=sorted(seq)[:5],
        good=sorted(seq, reverse=True)[:5],
    )


def study(x, n, c, path, reference, cash, pace, details):
    before = reference[n]["values"]["stress"]
    after = reference[n]["values"][c]
    weakest = after.index(min(after))
    values = {field: [] for field in ("2021", "2023", "losses", "deficit", "weak", "sum")}
    for mask in range(MASKS):
        z = delayed(x, path, mask)
        for y in STARTS:
            b = operate(z, n, "stress", first=y)
            values[str(y)].append(b.cash - START)
            if mask in (0, EVERY):
                expected = cash[str(y)]["scores"][n][c if mask else "stress"]
                require(
                    b.cash - START == expected["net"]
                    and len(b.orders) == expected["trades"]
                    and sum(t.quantity for t in b.orders) == expected["lots"],
                    "ENDPOINT",
                )
        series = []
        for i in range(COUNT):
            b = operate(z, n, "stress", span=(i, i + SIZE), audit=False)
            series.append(marked(b, DAYS[i + SIZE - 1]))
            if i % 125 == 0:
                pace.pace()
        if mask in (0, EVERY):
            require(series == (after if mask else before), "DAILY_ENDPOINT")
        values["losses"].append(sum(t < 0 for t in series))
        values["deficit"].append(sum(-v for v in series if v < 0))
        values["weak"].append(series[weakest])
        values["sum"].append(sum(series))
        pace.pace()
    effects = {k: contributions(v) for k, v in values.items()}
    changes = {}
    for scope, lo in (("2021", None), ("2023", None), ("weak", weakest)):
        a = changes[scope] = compare(x, z, n, c, scope, lo, details)
        require(a["total"] == effects[scope]["total"], "TRADES")
    return dict(
        weak=[DAYS[weakest], DAYS[weakest + SIZE - 1]],
        calendar=dates(after),
        effects=effects,
        masks=values,
        changes=changes,
    )


def run(check=False):
    x = build()
    cash = read(CASH)
    reference = read(STRESS)
    pace = src.Pacer()
    records = {}
    table = []
    details = []
    for n in NAMES_IN_STUDY:
        rows = records[n] = {}
        for c, path in SHIFTS.items():
            s = rows[c] = study(x, n, c, path, reference, cash, pace, details)
            days = s["calendar"]
            for p in PRODUCTS:
                a = s["effects"]
                loss = a["losses"]["effects"][p]
                table.append(
                    {
                        "账户": n,
                        "延迟情景": c,
                        "品种": NAMES[p],
                        "准时亏损窗": a["losses"]["off"],
                        "全晚亏损窗": a["losses"]["on"],
                        "相邻起点段数": len(days["clusters"]),
                        "最多互不重叠亏损窗": len(days["separate"]),
                        "该品种独自推迟新增亏损窗": loss["solo"],
                        "仅恢复该品种准时后亏损窗变化": loss["restored"],
                        "平均贡献亏损窗变化": loss["average"],
                        **{
                            k + "净变化平均贡献元": f"{a[k]['effects'][p]['average'] / 100:.2f}"
                            for k in ("2021", "2023", "weak")
                        },
                        "全期该品种直接净变化元": f"{s['changes']['2021']['by_product'].get(p, 0) / 100:.2f}",
                        "最弱窗口首日": s["weak"][0],
                        "最弱窗口末日": s["weak"][1],
                    }
                )
            print("Decomposed", n, c, days["negative"], len(days["separate"]), flush=True)
    publish(OUT, records, check)
    publish(HERE / "timing.csv", content(table), check)
    publish(HERE / "timing-orders.csv", content(details), check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
