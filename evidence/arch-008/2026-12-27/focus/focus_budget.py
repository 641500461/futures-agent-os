"""Attribution for adjacent risk tiers. Descriptive, after inspection of the PP F3 and CU C5 differences."""

from __future__ import annotations

import argparse
from collections import Counter

from focus_rules import HERE, KEYS, TIERS, PRODUCTS, YEARS, market, read, publish, require, src
from focus_eval import RESULT, BOTH, compare
from focus_walk import load_until, panel
from focus_tables import replay, REASONS, COST, amount, percent, title
from spread_account import identity
from spread_stability import file_buffer

META = "品种 编号 规则 低档 高档 成本"
HEADER = (
    META
    + " 低档笔数 高档笔数 共同 新增 挤掉 新增源于预算 新增源于占仓 新增净额元 挤掉原净额元 净增量元 去前三项元 去最好年度元 2026之前元 回撤变化元 低档超限 高档超限 共同交易不再超限 "
    + " ".join(f"{y}增量元" for y in YEARS)
)


def lost_limit(left, right):
    require(left.keys() == right.keys(), "MATCHED_POSITIONS")
    total = 0
    for i, t in left.items():
        u = right[i]
        require(t.priced.net == u.priced.net, "SAME_PNL")
        total += int(-t.priced.net > t.cap and -u.priced.net <= u.cap)
    return total


def audit(low, high):
    a, original = low
    b, current = high
    require(a.signals == b.signals, "IDENTICAL_SIGNALS")
    delta, _ = compare(a, b)
    first = {t.begin: t for t in a.orders}
    second = {t.begin: t for t in b.orders}
    shared = first.keys() & second.keys()
    relaxed = lost_limit({i: first[i] for i in shared}, {i: second[i] for i in shared})
    reasons = Counter()
    records = []
    for side, indices, opposite, orders in [
        (1, delta["added"], original, second),
        (-1, delta["removed"], current, first),
    ]:
        for i in indices:
            d = a.days[i]
            status = opposite[d]
            require(status in ("held", "capital", "budget"), "ADMISSION_CHANGE")
            reasons[side, status] += 1
            t = orders[i]
            records.append(
                (
                    d,
                    t.months[0],
                    "新增" if side > 0 else "挤掉",
                    REASONS[status],
                    amount(t.risk),
                    amount(side * t.priced.net),
                )
            )
    aa = a.metric
    bb = b.metric
    require(
        len(shared) == delta["kept"]
        and len(shared) + len(delta["added"]) == bb["trades"]
        and len(shared) + len(delta["removed"]) == aa["trades"],
        "UNION",
    )
    summary = [
        aa["trades"],
        bb["trades"],
        delta["kept"],
        len(delta["added"]),
        len(delta["removed"]),
        reasons[1, "budget"],
        reasons[1, "held"],
        *[amount(delta[k]) for k in ("contribution", "foregone", "delta", "ex3", "after_year")],
        amount(delta["delta"] - delta["annual"]["2026"]),
        amount(bb["dd"] - aa["dd"]),
        aa["breach"],
        bb["breach"],
        relaxed,
        *[amount(delta["annual"][str(y)]) for y in YEARS],
    ]
    return summary, sorted(records)


def run(check=False):
    data = load_until(YEARS[-1] + 1)
    scores = read(RESULT)["products"]
    summary, a = file_buffer(HEADER)
    details, b = file_buffer(META + " 交易日 合约 类别 另一档未成交原因 计划风险元 增量元")
    pace = src.Pacer()
    n = m = 0
    for p in PRODUCTS:
        x = panel(data, p)
        for key in KEYS[p]:
            for case in BOTH:
                views = [replay(x, None, scores[p]["accounts"][identity(key, t)], case) for t in TIERS]
                for i, (u, v) in enumerate(zip(TIERS, TIERS[1:])):
                    head = [market.NAMES[p], key, title(p, key), percent(u), percent(v), COST[case]]
                    delta, moves = audit(views[i], views[i + 1])
                    require(len(head) + len(delta) == len(HEADER.split()), "COLUMNS")
                    a.writerow([*head, *delta])
                    n += 1
                    for move in moves:
                        b.writerow([*head, *move])
                        m += 1
                pace.pace()
    require(n == 210, "ALL_SIX_TIERS")
    for tag, buf in (("budget", summary), ("budget-changes", details)):
        publish(HERE / f"{tag}.csv", buf.getvalue().encode("utf-8-sig"), check)
    print(n, "adjacent tier comparisons", m, "changes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
