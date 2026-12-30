"""Cash and opportunity cost of combining the three existing watches. Historical diagnostic only."""

from __future__ import annotations

import argparse
from collections import Counter
from types import SimpleNamespace

from session_source import prior, STUDY, PREVIOUS, SWING, require, read, publish, costs, stamp
from session_confirmation import table
from session_eval import quantiles, WIDTHS
from session_labels import SCENARIO, money
from session_reconcile import tariff
from cashbook import price, Account, Record
from weekly_priority import PP, CORN, FUEL
from weekly_distribution import distribution
from specialized_eval import archive_series
from subbar_compare import revised
from five_check import adjust
from swing_book import opening
from swing_paths import event_id, Result

PLAN = read(STUDY / "watch-capacity-plan.json")
MODES = ("pair", "three", "three_retry")
TITLES = ("聚丙烯与玉米", "加入燃料油仅一次", "加入燃料油可重试")
PAIRS = ((0, 1), (1, 2), (0, 2))
NAMES = (PP, CORN, FUEL)
require(set(PLAN["accounts"]) == set(MODES), "FROZEN_SCOPE")


def select(signals, cash, count):
    for index, (name, proposal) in enumerate(signals):
        if proposal["risk"] > prior.limit(cash):
            count["budget"] += 1
        elif proposal["reserve"] > cash:
            count["capital"] += 1
        else:
            count["competing"] += len(signals) - index - 1
            return name, proposal
    return None


def path_for(name, event, retry):
    path = event["paths"]["base"]
    if retry and name == FUEL and isinstance(path, str) and path in ("band", "empty"):
        return event["paths"]["delay"], True
    return path, False


def book(rows, mode, case):
    days = [r["day"] for r in rows]
    a = Account(days, [0] * len(days))
    count = Counter()
    signals = NAMES[:2] if mode == "pair" else NAMES
    busy = -1
    for i, row in enumerate(rows):
        options = []
        for name in signals:
            p, k = name.split("/")
            if event := row["events"].get(p, {}).get(k):
                options.append((name, event))
        count["signals"] += len(options)
        if i <= busy:
            count["held"] += len(options)
            a.stages["occupied"] += 1
            continue
        selected = select(options, a.cash, count)
        if not selected:
            a.stages["idle"] += 1
            continue
        name, proposal = selected
        path, repeated = path_for(name, proposal, mode == "three_retry")
        count["retries"] += int(repeated)
        if isinstance(path, str):
            require(path in ("band", "empty"), "CAPACITY_UNMARKED")
            a.stages[path] += 1
            count[path] += 1
            continue
        leg = SimpleNamespace(**path)
        v = price(leg, case)
        busy = i + len(v.pnl) - 1
        require(i <= busy < len(days) and days[busy] == leg.through and days[i][:4] == days[busy][:4], "NO_OVERFLOW")
        require(not a.orders or a.orders[-1].leg.end < leg.start, "CONCURRENT")
        cols = tuple(proposal["products"])
        require(len(cols) == len(proposal["months"]) == len(leg.costs) == 1 + int(name == FUEL), "LEGS")
        require(all(len(line) == len(cols) for line in leg.marks), "PAIR_FIELDS")
        for j, p in enumerate(cols):
            gross = sum(x[j] for x in leg.marks)
            tariff(p, days[i], days[busy], proposal["side"] * (1 - 2 * j), gross, leg.costs[j])
        a.net[i : busy + 1] = v.pnl
        a.orders.append(
            Record(
                name,
                proposal["side"],
                cols,
                tuple(proposal["months"]),
                i,
                busy,
                a.cash,
                prior.limit(a.cash),
                proposal["risk"],
                proposal["reserve"],
                leg,
                v,
                [int(repeated)],
            )
        )
        count["retried_fills"] += int(repeated)
        a.cash += v.net
        count["trades"] += 1
        a.stages["trades"] += 1
    require(
        count["signals"]
        == sum(count[k] for k in ("held", "competing", "budget", "capital", "band", "empty", "trades")),
        "CAPACITY_FLOW",
    )
    require(sum(a.net) + prior.START == a.cash and a.metric["over_cap"] == 0, "CAPACITY_NAV")
    return a, count


def finer(series):
    # PP and corn previously checked on their own five-minute grid, before the spread study.
    # Apply only the stored cash and risk adjustments. Intrabar timestamps were not retained.
    x = revised(series, read(PREVIOUS / "subbar-edits.json.gz"))
    data = read(SWING / "five-derived.json.gz")["years"]
    for rule in (PP, CORN):
        p, k = rule.split("/")
        items, _ = adjust(p, data)
        for v, f in zip(x, items, strict=True):
            require(v["day"] == f.date, "DATE_SHIFT")
            info = v["events"].get(p, {}).get(k)
            horizon, sign = opening(p, f, k)
            require(sign == (info["side"] if info else 0), "FIVE_DIRECTION")
            if not sign:
                continue
            require(
                f.symbol == info["months"][0] and tuple(f.checks[horizon]) == (info["risk"], info["reserve"]),
                "FIVE_BUDGET",
            )
            raw = f.paths[event_id(horizon, sign, "base")]
            entry = info["paths"]["base"]
            if isinstance(raw, str):
                require(entry == raw, "FIVE_MISS")
                continue
            z = Result(*raw)
            require((entry["start"], entry["end"]) == (z.start_minute, z.end_minute), "COARSE_TIME")
            # The archived difference is attached to the same quarter-hour and trading date.
            info["paths"]["base"] = {
                **entry,
                "marks": [[n] for n in z.marks],
                "reason": z.reason,
                "thin": z.thin,
                "gap": z.gap,
                "tie": z.tie,
                "margin": z.margin,
                "costs": [[z.opening, z.closing, z.opening2, z.closing2, z.in_tick, z.out_tick, costs(p)[2]]],
            }
    return x


def increment(old, new, index):
    require(old.days == new.days, "EQUAL_DATES")

    def pnl(b):
        return {(r.begin, r.key): r.priced.net for r in b.orders}

    x = pnl(old)
    y = pnl(new)
    same = x.keys() & y.keys()
    lost = x.keys() - same
    extra = y.keys() - same
    require(all(x[k] == y[k] for k in same), "MATCHED_PRICES")
    delta = [b - a for a, b in zip(old.net, new.net, strict=True)]
    lost_net = sum(x[k] for k in lost)
    added_net = sum(y[k] for k in extra)
    require(sum(delta) == added_net - lost_net, "DISPLACEMENT")
    annual = Counter()
    for d, n in zip(old.days, delta, strict=True):
        annual[d[:4]] += n
    bounds = [] if index is None else [quantiles(delta, w, [20261223, 1524, index, w]) for w in WIDTHS]
    return dict(
        net=sum(delta),
        same=len(same),
        lost=len(lost),
        added=len(extra),
        lost_net=lost_net,
        added_net=added_net,
        annual=annual,
        bounds=bounds,
    )


def run(check=False):
    raw, _ = archive_series()
    prior_pair = read(PREVIOUS / "common-capital.json")["results"]["pair"]
    data = {}
    cases = []
    comparison = []
    trades = []
    for minutes, series in ((15, raw), (5, finer(raw))):
        for case in PLAN["cases"]:
            stored = []
            head = [minutes, SCENARIO[case]]
            unit = dict(books={}, increments={})
            for name, mode in zip(TITLES, MODES, strict=True):
                a, counts = book(series, mode, case)
                m = a.metric
                if minutes == 15 and mode == "pair":
                    earlier = prior_pair[case]["metrics"]
                    require(
                        all(m[k] == earlier[k] for k in ("annual", "net", "dd", "gross", "fee", "slip", "trades")),
                        "PAIR_CHANGED",
                    )
                by = Counter()
                for j, t in enumerate(a.orders, 1):
                    by[t.key] += t.priced.net
                    if minutes == 15 and case == "base":
                        v = t.priced
                        trades.append(
                            [
                                name,
                                j,
                                t.key,
                                "/".join(t.months),
                                "多" if t.side == 1 else "空",
                                t.micro[0],
                                a.days[t.begin],
                                stamp(t.leg.start),
                                a.days[t.end],
                                stamp(t.leg.end),
                                *[
                                    money(n)
                                    for n in (
                                        t.before,
                                        t.cap,
                                        t.risk,
                                        sum(map(sum, t.leg.marks)),
                                        v.fee_in + v.fee_out,
                                        v.slip_in + v.slip_out,
                                        v.net,
                                        t.before + v.net,
                                    )
                                ],
                            ]
                        )
                require(sum(by.values()) == m["net"], "CONTRIBUTIONS")
                weekly = distribution(a)
                unit["books"][mode] = dict(metric=m, weekly=weekly, counts=counts, by=by, daily=a.net)
                cases.append(
                    [
                        *head,
                        name,
                        *[
                            counts[k]
                            for k in (
                                "signals",
                                "held",
                                "competing",
                                "budget",
                                "capital",
                                "band",
                                "empty",
                                "retries",
                                "retried_fills",
                                "trades",
                            )
                        ],
                        *[money(m[k]) for k in ("gross", "fee", "slip", "penalty", "net", "dd", "ex3")],
                        m["breach"],
                        money(m["net"] - m["annual"]["2026"]),
                        *[money(m["annual"][str(y)]) for y in range(2021, 2027)],
                        *[money(by[k]) for k in NAMES],
                        weekly["positive_52"],
                        money(weekly["worst_52"]),
                    ]
                )
                stored.append(a)
            for j, (lo, hi) in enumerate(PAIRS):
                res = increment(stored[lo], stored[hi], j if minutes == 15 and case == "base" else None)
                unit["increments"][MODES[hi] + "-" + MODES[lo]] = res
                comparison.append(
                    [
                        *head,
                        TITLES[lo],
                        TITLES[hi],
                        res["same"],
                        res["lost"],
                        res["added"],
                        *[money(res[k]) for k in ("lost_net", "added_net", "net")],
                        *[money(res["annual"][str(y)]) for y in range(2021, 2027)],
                        *[money(min((item[k] for item in res["bounds"]), default=None)) for k in ("low", "joint")],
                    ]
                )
            data[f"{minutes}/{case}"] = unit
    publish(STUDY / "watch-capacity.json.gz", data, check)
    table(
        "watch-capacity",
        "执行分钟 情景 账户 信号 持仓跳过 同日冲突 预算拦截 保证金不足 价格越界 无量 重试次数 重试成交 笔数 毛额元 手续费元 滑点元 薄量扣减元 净额元 日末最大回撤元 去前三笔元 超限数 至2025年末元 2021元 2022元 2023元 2024元 2025元 2026元 聚丙烯贡献元 玉米贡献元 燃料油对冲贡献元 52周盈利窗口 最差52周元",
        cases,
        check,
    )
    table(
        "watch-delta",
        "执行分钟 情景 原账户 加入后 保留笔数 被替代笔数 新增笔数 被替代净额元 新增净额元 净变化元 2021元 2022元 2023元 2024元 2025元 2026元 单项下界元 1000项下界元",
        comparison,
        check,
    )
    table(
        "watch-trades",
        "账户 序号 规则 合约 第一腿方向 重试成交 入场交易日 入场北京时间 退出交易日 退出北京时间 入场前权益元 预算元 风险估计元 毛额元 手续费元 滑点元 净额元 退出后权益元",
        trades,
        check,
    )
    print("shared", len(cases), "differences", len(comparison), "base executions", len(trades))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
