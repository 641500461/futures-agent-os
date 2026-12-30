"""Matched account economics. Keep absolute strategy tests separate from incremental tests."""

from __future__ import annotations
from collections import Counter
from itertools import accumulate
from fractions import Fraction
import argparse

from quality_rules import (
    HERE,
    START,
    STARTS,
    DAYS,
    BOTH,
    PRODUCTS,
    NAMES,
    SPECS,
    PAIRS,
    REFERENCE,
    read,
    publish,
    src,
    require,
    build,
    PREV,
)
from quality_book import operate
from quality_eval import CASH, RESULT, PAIR
from protect_labels import content

OUT = HERE / "comparison.json.gz"


def bounds(rows):
    return [min((v[k] for v in rows), default=None) for k in ("low", "corrected", "joint")]


def robust(rows):
    return len(rows) == 3 and all(min(v[k] for k in ("low", "corrected", "joint")) > 0 for v in rows)


def account_ref(name):
    market = SPECS[name][2]
    return REFERENCE if market == "pool" else market + ".one"


def ratio(marks):
    """Compare exact daily peak fractions instead of rounded percentages."""
    high = START
    biggest = Fraction(0)
    for mark in accumulate(marks, initial=START):
        high = max(high, mark)
        if (high - mark) * biggest.denominator > biggest.numerator * high:
            biggest = Fraction(high - mark, high)
    return biggest


def distribution(b):
    # Contribution by entry date is kept whole even if the fill closes several days later.
    risk = sum(t.risk for t in b.orders)
    held = sum((t.end - t.begin + 1) * t.reserve for t in b.orders)
    days = sorted(b.net)
    width = (len(days) + 19) // 20
    return dict(
        plan=risk,
        capital_days=held,
        paid_days=sum(t.end - t.begin + 1 for t in b.orders),
        daily_tail=round(sum(days[:width]) / width),
        worst_day=days[0],
        active=len([d for d in days if d]),
        roi_plan=round(100 * (b.cash - START) / risk, 6) if risk else None,
    )


def excluded(day_values):
    yearly = Counter()
    for day, v in day_values.items():
        yearly[day[:4]] += v
    top = sorted(((v, y) for y, v in yearly.items() if v > 0), reverse=True)
    remains = [v for d, v in day_values.items() if v > 0 and (not top or d[:4] != top[0][1])]
    both = sum(yearly.values()) - sum(v for v, y in top[:1]) - sum(sorted(remains, reverse=True)[:3])
    worst_two = sum(yearly.values()) - sum(v for v, y in top[:2])
    return dict(
        best_years=[y for v, y in top[:2]],
        ex_two_years=worst_two,
        after_both=both,
        positive_dates=sum(k > 0 for k in day_values.values()),
        negative_dates=sum(k < 0 for k in day_values.values()),
        winning_years=len(top),
        losing_years=sum(u < 0 for u in yearly.values()),
    )


def trace(left, right):
    changes = Counter()
    by_market = Counter()
    marginal = Counter()
    sub = Counter()
    plus = minus = 0
    for b, sign in ((left, -1), (right, 1)):
        for t in b.orders:
            s = t.signal
            changes[DAYS[s.i]] += sign * t.priced.net
            by_market[s.p] += sign * t.priced.net
            marginal[s.p] += sign * t.quantity
            sub[DAYS[s.i][:4]] += sign * t.quantity
    m = excluded(changes)
    delta = right.cash - left.cash
    require(sum(changes.values()) == sum(by_market.values()) == delta, "CHANGES")
    one = {t.signal.key: t for t in left.orders}
    two = {t.signal.key: t for t in right.orders}
    per_tick = 0
    for k in one.keys() & two.keys():
        a, b = one[k], two[k]
        require(a.leg.start == b.leg.start and a.leg.end == b.leg.end, "COMMON_PATH")
        plus += max(0, b.quantity - a.quantity)
        minus += max(0, a.quantity - b.quantity)
        per_tick += (b.quantity - a.quantity) * sum(a.leg.costs[0][4:6])
    return dict(
        **m,
        delta=delta,
        markets=dict(by_market),
        lots=dict(marginal),
        annual_lots=dict(sub),
        plus=plus,
        minus=minus,
        tick=per_tick,
        fixed_extra_tick=round(delta / per_tick, 3)
        if per_tick > 0 and not minus and one.keys() == two.keys()
        else None,
    )


def passes(a, b, frac_a, frac_b):
    return (
        b["net"] > a["net"]
        and b["dd"] <= a["dd"]
        and frac_b <= frac_a
        and b["positive"] * a["negative"] >= a["positive"] * b["negative"]
    )


def account_data(x, year, c, prior, pairs, totals, pace):
    books = {}
    ratios = {}
    profiles = {}
    for name in SPECS:
        b = books[name] = operate(x, name, c, year, audit=False)
        ratios[name] = ratio(b.net)
        profiles[name] = distribution(b)
        require(
            b.net == prior["daily"][name][c]["net"]
            and abs(100 * float(ratios[name]) - prior["scores"][name][c]["dd_pct"]) < 1e-6,
            "UNROUNDED",
        )
    for question, left, right in PAIRS:
        ref = prior["scores"][left][c]
        current = prior["scores"][right][c]
        k = left + ">" + right
        diff = pairs[k][c]
        extra = trace(books[left], books[right])
        require(extra["delta"] == diff["delta"] and extra["annual_lots"].keys() <= diff["annual"].keys(), "LINK")
        joint = passes(ref, current, ratios[left], ratios[right])
        without = diff["after_year"] > 0 and diff["ex3"] > 0
        cut = robust(diff["bounds"])
        extra.update(
            all_metrics=joint,
            after_deletion=without,
            confidence=cut,
            dd_points=round(current["dd_pct"] - ref["dd_pct"], 6),
            factor=round(current["factor"] - ref["factor"], 6),
        )
        q = totals[k]
        q["all_metrics"] &= joint
        q["after_deletion"] &= without
        q["confidence"] &= cut
        q["periods"][str(year) + "_" + c] = extra
    pace.pace()
    return profiles


def run(check=False):
    x = build()
    account = read(RESULT)["accounts"]
    cash = read(CASH)
    paired = read(PAIR)
    prior = read(PREV / "evaluation.json.gz")["accounts"]
    pace = src.Pacer()
    totals = {
        a + ">" + b: dict(
            all_metrics=True, after_deletion=True, confidence=True, left=a, right=b, question=g, periods={}
        )
        for g, a, b in PAIRS
    }
    risk = {}
    for y in STARTS:
        for c in BOTH:
            risk[str(y) + "_" + c] = account_data(x, y, c, cash[str(y)], paired[str(y)], totals, pace)
    table = []
    for key, row in totals.items():
        for slot, v in row["periods"].items():
            y, c = slot.split("_")
            ref = paired[y][key][c]
            a = ref["change"]
            table.append(
                {
                    "起点": y,
                    "成本": c,
                    "对照": row["left"],
                    "试验": row["right"],
                    "场景三项达标": int(v["all_metrics"]),
                    "四组均达标": int(row["all_metrics"]),
                    "四组删减后为正": int(row["after_deletion"]),
                    "四组校正后为正": int(row["confidence"]),
                    "净变化元": f"{v['delta'] / 100:.2f}",
                    "回撤变化元": f"{ref['dd'] / 100:.2f}",
                    "回撤变化百分点": v["dd_points"],
                    "盈利因子变化": v["factor"],
                    "共同交易加手": v["plus"],
                    "共同交易减手": v["minus"],
                    "共同交易变化元": f"{a['repriced'] / 100:.2f}",
                    "新增笔数": a["added"],
                    "新增净元": f"{a['extra'] / 100:.2f}",
                    "失去笔数": a["dropped"],
                    "失去净元": f"{a['lost'] / 100:.2f}",
                    "有利年数": v["winning_years"],
                    "不利年数": v["losing_years"],
                    "去两个最优年后差额元": f"{v['ex_two_years'] / 100:.2f}",
                    "去最优年再去三日后差额元": f"{v['after_both'] / 100:.2f}",
                    "固定加手损益平衡每边再加跳数": v["fixed_extra_tick"],
                    **{NAMES[p] + "差额元": f"{v['markets'].get(p, 0) / 100:.2f}" for p in PRODUCTS},
                }
            )
    tests = {}
    for n, m in account.items():
        root = account_ref(n)
        if n == root:
            continue
        r = totals[root + ">" + n]
        tests[n] = dict(
            economic=m["gate"]["cost_and_tail"],
            level=m["gate"]["full"],
            joint=r["all_metrics"],
            deletion=r["after_deletion"],
            confidence=r["confidence"],
            complete=m["gate"]["full"] and r["all_metrics"] and r["after_deletion"] and r["confidence"],
        )
    groups = {}
    for title, names in (
        ("pool", [n for n in tests if SPECS[n][2] == "pool"]),
        ("product", [n for n in tests if SPECS[n][2] != "pool"]),
    ):
        groups[title] = {k: [n for n in names if tests[n][k]] for k in next(iter(tests.values()))}
    # Distinct daily cash vectors. Zero or duplicate changes do not constitute additional evidence.
    fingerprints = {tuple(tuple(cash[str(y)]["daily"][n][c]["net"]) for y in STARTS for c in BOTH) for n in SPECS}
    former = {}
    for n in ("old5.one", "base.one", "base.dynamic", "end.dynamic", "flow.dynamic"):
        for y in STARTS:
            for c in BOTH:
                key = str(y) + "_" + c
                ref = prior[n]["metrics" if y == 2021 else "recent"][c]
                former.setdefault(n, {})[key] = {
                    k: ref[k]
                    for k in (
                        "net",
                        "gross",
                        "fee",
                        "slip",
                        "dd",
                        "dd_pct",
                        "factor",
                        "winrate",
                        "trades",
                        "lots",
                        "annual",
                        "counts",
                    )
                }
    print("Objective", groups["pool"]["joint"], "unique account histories", len(fingerprints))
    print("Complete", groups["pool"]["complete"], groups["product"]["complete"])
    publish(
        OUT,
        dict(profiles=risk, comparisons=totals, tests=tests, groups=groups, unique=len(fingerprints), former=former),
        check,
    )
    publish(HERE / "attribution.csv", content(table), check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
