"""Detailed decomposition of the unchanged PP historical comparison, separate from the weekly store."""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import accumulate
from bisect import bisect_right
from types import SimpleNamespace

from spread_source import HERE, DAYS, YEARS, START, budget, read, publish, src, require
from spread_statistics import WIDTHS, synchronized
from spread_labels import amount
from spread_stability import file_buffer, days252
from verify_spread_tables import rows, money
from pp_audit import archive_series, rows as shortlist, pp
from cashbook import price, Account, Record

STUDY = read(HERE / "pp-review.json")
DELTA = "增量"
require(tuple(STUDY["policies"]) == pp.POLICIES and tuple(STUDY["costs"]) == tuple(pp.COSTS), "PP_SCOPE")


def simulate(archive, names, case, tier):
    days = tuple(r["day"] for r in archive)
    a = Account(days, [0] * len(days))
    after = -1
    for i, row in enumerate(archive):
        if i <= after:
            a.stages["occupied"] += 1
            continue
        for rule in names:
            p, k = rule.split("/")
            proposal = row["events"].get(p, {}).get(k)
            if not proposal:
                continue
            risk, reserve = proposal["risk"], proposal["reserve"]
            cap = budget(tier if rule == pp.PP else 1000, a.cash)
            if risk > cap or reserve > a.cash:
                continue
            path = proposal["paths"]["base"]
            retry = rule == pp.FUEL and isinstance(path, str) and path in ("band", "empty")
            if retry:
                path = proposal["paths"]["delay"]
            if isinstance(path, str):
                require(path in ("band", "empty"), "BAD_EXIT")
                a.stages[path] += 1
                break
            leg = SimpleNamespace(**path)
            posted = price(leg, case)
            after = i + len(posted.pnl) - 1
            require(
                i <= after < len(days) and days[after] == leg.through and days[i][:4] == leg.through[:4], "DEADLINE"
            )
            require(len(proposal["months"]) == len(leg.costs) == 1 + int(rule == pp.FUEL), "PP_LEGS")
            t = Record(
                rule,
                proposal["side"],
                tuple(proposal["products"]),
                tuple(proposal["months"]),
                i,
                after,
                a.cash,
                cap,
                risk,
                reserve,
                leg,
                posted,
                [int(retry)],
            )
            a.orders.append(t)
            a.stages["trades"] += 1
            a.net[i : after + 1] = posted.pnl
            a.cash += posted.net
            break
        else:
            a.stages["idle"] += 1
    require(a.cash - START == sum(a.net) == sum(t.priced.net for t in a.orders), "PP_CASH")
    return a


def validate_weekly(a, reports):
    path = list(accumulate(a.net, initial=0))
    require(len(reports) == 312 and reports[-1]["截至"] == DAYS[-1], "PAIRED_WEEKS")
    for r in reports:
        count = bisect_right(a.days, r["截至"])
        openers = [t for t in a.orders if t.begin < count]
        closers = [t for t in a.orders if t.end < count]
        fee = sum(t.priced.fee_in for t in openers) + sum(t.priced.fee_out for t in closers)
        slip = sum(t.priced.slip_in for t in openers) + sum(t.priced.slip_out for t in closers)
        closed = sum(t.priced.net for t in closers)
        require(int(r["累计开仓"]) == len(openers) and int(r["累计平仓"]) == len(closers), "MATCH_COUNTS")
        require(fee == money(r, "累计手续费元") and slip == money(r, "累计滑点元"), "MATCH_COST")
        require(
            closed == money(r, "累计已实现元")
            and path[count] == money(r, "含浮动净额元") == closed + money(r, "未平仓浮动元"),
            "MATCH_WEEKLY",
        )
    require(a.metric["dd"] == money(reports[-1], "日末最大回撤元"), "DRAWDOWN")


def changes(a, b):
    require(a.days == b.days, "EQUAL_DAYS")
    left, right = ({(t.begin, t.key): t for t in r.orders} for r in (a, b))
    out = []
    for k in sorted(left.keys() | right.keys()):
        if k in left and k in right:
            u, v = left[k], right[k]
            require(u.priced == v.priced and u.months == v.months and u.side == v.side, "IDENTICAL_TRADE")
        elif k in left:
            out.append((-1, left[k]))
        else:
            out.append((1, right[k]))
    require(sum(sign * t.priced.net for sign, t in out) == b.cash - a.cash, "DELTA")
    return out


def describe(days, path, trades):
    gross = fee = slip = 0
    units = []
    cash = Counter()
    for d, amount_today in zip(days, path, strict=True):
        cash[d[:4]] += amount_today
    for sign, t in trades:
        gross += sign * sum(sum(c) for c in t.leg.marks)
        fee += sign * (t.priced.fee_in + t.priced.fee_out)
        slip += sign * (t.priced.slip_in + t.priced.slip_out)
        units.append(sign * t.priced.net)
    net = sum(path)
    require(net == gross - fee - slip == sum(units), "SPLIT")
    winners = sorted((x for x in units if x > 0), reverse=True)
    loss = -sum(x for x in units if x < 0)
    peak = day_net = drawdown = 0
    for d in path:
        day_net += d
        peak = max(peak, day_net)
        drawdown = max(drawdown, peak - day_net)
    return dict(
        gross=gross,
        fee=fee,
        slip=slip,
        net=net,
        dd=drawdown,
        annual=dict(cash),
        count=len(units),
        winrate=round(100 * len(winners) / len(units), 4) if units else None,
        factor=round(sum(winners) / loss, 6) if loss else None,
        ex1=net - sum(winners[:1]),
        ex3=net - sum(winners[:3]),
        exyear=net - max(0, max(cash.values())),
        windows=days252(days, path),
    )


def run(check=False):
    hist = shortlist(archive_series()[0])
    require(tuple(row["day"] for row in hist) == DAYS, "HISTORY_ONLY")
    archive = list(rows("pp-history"))
    pace = src.Pacer()
    paths = {}
    summary = {}
    changed, writer = file_buffer(
        "组合 成本 变化 交易日 规则 合约 方向 平仓日 限额元 计划风险元 该笔手续费元 该笔滑点元 该笔净额元 对变化的贡献元"
    )
    for scope, names in pp.SCOPES.items():
        for case, cost in pp.COSTS.items():
            low, high = books = [simulate(hist, names, case, tier) for tier in (1000, 1500)]
            delta = changes(low, high)
            for sign, t in delta:
                r = t.priced
                writer.writerow(
                    [
                        scope,
                        cost,
                        "新增" if sign == 1 else "被占用",
                        DAYS[t.begin],
                        t.key,
                        "/".join(t.months),
                        "多" if t.side == 1 else "空",
                        DAYS[t.end],
                        amount(t.cap),
                        amount(t.risk),
                        amount(r.fee_in + r.fee_out),
                        amount(r.slip_in + r.slip_out),
                        amount(r.net),
                        amount(sign * r.net),
                    ]
                )
            for b, policy in zip(books, pp.POLICIES, strict=True):
                dates = [r for r in archive if (r["组合"], r["成本"], r["聚丙烯预算"]) == (scope, cost, policy)]
                validate_weekly(b, dates)
                key = scope, cost, policy
                paths[key] = b.net
                result = describe(DAYS, b.net, [(1, t) for t in b.orders])
                require(
                    all(
                        result[k] == b.metric[k]
                        for k in ("net", "gross", "dd", "fee", "slip", "ex1", "ex3", "annual", "winrate", "factor")
                    ),
                    "PP_DETAIL",
                )
                summary[key] = result
            key = scope, cost, DELTA
            paths[key] = [v - u for u, v in zip(low.net, high.net, strict=True)]
            summary[key] = describe(DAYS, paths[key], delta)
            pace.pace()
    require(len(summary) == 12, "COMPARISONS")
    checks = [synchronized(paths, w, family=12, wider=2000, pace=pace) for w in WIDTHS]
    headers = (
        "组合 成本 聚丙烯预算 成交或变动笔数 胜率% 盈利因子 毛额元 手续费元 滑点元 净额元 日末回撤元 "
        "去最大贡献元 去前三贡献元 去最佳年元 正252日 总252日 最低252日元 最低单项元 最低12项元 最低2000项元 "
        + " ".join(f"{y}元" for y in YEARS)
    )
    report, sheet = file_buffer(headers)
    result = []
    for key, r in summary.items():
        windows = r["windows"]
        b = [v[key] for v in checks]
        profile = [*key, r["count"], r["winrate"] if key[-1] != DELTA else "", r["factor"] if key[-1] != DELTA else ""]
        amounts = [r[k] for k in ("gross", "fee", "slip", "net", "dd", "ex1", "ex3", "exyear")]
        more = [
            windows["weakest"],
            *(min(item[k] for item in b) for k in ("low", "corrected", "joint")),
            *(r["annual"][str(y)] for y in YEARS),
        ]
        sheet.writerow([*profile, *map(amount, amounts), windows["positive"], windows["count"], *map(amount, more)])
        result.append(dict(scope=key[0], cost=key[1], policy=key[2], metrics=r, bounds=b))
    publish(HERE / "pp-review-results.json", result, check)
    publish(HERE / "pp-robustness.csv", report.getvalue().encode("utf-8-sig"), check)
    publish(HERE / "pp-attribution.csv", changed.getvalue().encode("utf-8-sig"), check)
    print("PP retrospective review", len(result), "curves", len(archive), "week-end checks including final stub")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
