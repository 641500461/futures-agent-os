"""A separate, predeclared comparison of the cost of waiting for agreement.

Always restrict the combined book to a single trade across all markets.
"""

from __future__ import annotations
from dataclasses import dataclass
from types import SimpleNamespace
import argparse
import csv
from io import StringIO

from session_source import PRODUCTS, CASES, NAMES, STUDY, prior, require, read, publish, stamp, NAMES_BY_SLOT
from session_eval import gates, quantiles, WIDTHS
from session_ledger import RIDGE, tape, arm
from session_learning import forecasts, locked
from session_paths import unpack
from session_reconcile import account
from session_labels import money, EXIT, SCENARIO
from cashbook import Account, Record, price

PLAN = read(STUDY / "confirmation-plan.json")
JOINT = "ALL"


@dataclass(frozen=True)
class Offer:
    p: str
    s: str
    slot: int
    side: int
    support: int
    confirmed: bool
    item: list


def agreement(votes):
    require(len(votes) == 2 and all(s in (None, 0, 1, -1) for s in votes), "VOTE_COUNT")
    if None in votes or not sum(votes):
        return None
    return (1 if sum(votes) > 0 else -1, abs(sum(votes)))


def choice(options, confirmed, reverse, cash):
    # Break before evaluating a later signal as soon as an admissible clock exists.
    reason = "idle"
    for slot in range(3):
        eligible = []
        for offer in options:
            if offer.slot != slot or (confirmed and not offer.confirmed):
                continue
            risk, reserve = arm(offer.item, -offer.side if reverse else offer.side)[:2]
            if risk > prior.limit(cash):
                reason = "budget"
            elif reserve > cash:
                reason = "capital"
            else:
                eligible.append(((-offer.support, risk, offer.p), offer))
        if eligible:
            return min(eligible, key=lambda t: t[0])[1], "admitted"
    return None, reason


def book_for(opportunities, days, confirm, flat, case):
    require(case in CASES and days == sorted(set(days)), "CLOCK_ORDER")
    b = Account(days, [0] * len(days))
    busy = -1
    reverse = case == "reverse"
    pos = 4 * int(flat) + dict(delay=1, combined=1, shorter=2, longer=3).get(case, 0)
    for i, options in enumerate(opportunities):
        if i <= busy:
            b.stages["occupied"] += 1
            continue
        offer, state = choice(options, confirm, reverse, b.cash)
        if offer is None:
            b.stages[state] += 1
            continue
        require(not flat or offer.slot < 2, "DAY_ONLY")
        sign = -offer.side if reverse else offer.side
        obj = arm(offer.item, sign)
        path = unpack(offer.p, days, i, obj, pos)
        if isinstance(path, str):
            require(path in ("band", "empty"), "UNMARKABLE")
            b.stages[path] += 1
            continue
        leg = SimpleNamespace(**path)
        priced = price(leg, case)
        busy = i + len(priced.pnl) - 1
        require(i <= busy < len(days) and days[busy] == leg.through and days[i][:4] == days[busy][:4], "DATE_EXIT")
        require(leg.start <= leg.end and (not b.orders or b.orders[-1].leg.end < leg.start), "OVERLAP")
        b.net[i : busy + 1] = priced.pnl
        b.orders.append(
            Record(
                NAMES_BY_SLOT[offer.slot],
                sign,
                (offer.p,),
                (offer.s,),
                i,
                busy,
                b.cash,
                prior.limit(b.cash),
                obj[0],
                obj[1],
                leg,
                priced,
                [offer.support, int(offer.confirmed)],
            )
        )
        b.cash += priced.net
        b.stages["trades"] += 1
    require(
        sum(b.stages.values()) == len(days) == len(opportunities) and prior.START + sum(b.net) == b.cash, "CASH_CHECK"
    )
    return b


def proposals(p, days):
    rows = [r for r in tape(p) if r[0][:4] >= "2023"]
    require(days == [r[0] for r in rows], "MARKET_DATES")
    result = {v: [[] for _ in days] for v in (True, False)}
    plan = locked(p)
    for k in RIDGE:
        sign, _ = forecasts(rows, k, plan)
        for i, (d, s, _, slots) in enumerate(rows):
            if (entry := slots[k.slot]) and (decision := agreement(entry[0])):
                side, n = decision
                result[k.flat][i].append(Offer(p, s, k.slot, side, n, side == sign.get(d), entry))
    return result


def table(name, header, rows, check):
    buf = StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header.split())
    for row in rows:
        require(len(header.split()) == len(row), "COLUMN_COUNT")
        w.writerow(row)
    publish(STUDY / (name + ".csv"), buf.getvalue().encode("utf-8-sig"), check)


def run(check=False):
    days = [d for d in prior.dates()[0] if d[:4] >= "2023"]
    full = {flat: [[] for _ in days] for flat in (False, True)}
    tables = []
    trades = []
    results = {}
    scenarios = []
    for pi, p in enumerate((*PRODUCTS, JOINT)):
        if p != JOINT:
            options = proposals(p, days)
            for flat in (False, True):
                for bucket, entries in zip(full[flat], options[flat], strict=True):
                    bucket.extend(entries)
        else:
            options = full
        for ind, policy in enumerate(PLAN["policies"]):
            flat = policy.startswith("day")
            confirm = policy.endswith("confirmed")
            group = {c: book_for(options[flat], days, confirm, flat, c) for c in CASES}
            for c, b in group.items():
                account(None if p == JOINT else p, c, b)
            book = group["base"]
            m = {c: b.metric for c, b in group.items()}
            a = m["base"]
            bounds = []
            if a["net"] > 0:
                bounds = [quantiles(book.net, w, [20261223, 1526, pi, ind, w]) for w in WIDTHS]
            pre = gates(m, "ridge", bounds)["pre"]
            omit = a["net"] - max(a["annual"].values())
            eligible = pre and omit > 0
            signals = sum(any((not confirm or q.confirmed) for q in row) for row in options[flat])
            results[p + "/" + policy] = dict(
                metrics=m, bounds=bounds, economic=eligible, omit_best_year=omit, signals=signals
            )
            head = [NAMES.get(p, "十品种共用"), p, policy]
            tables.append(
                [
                    *head,
                    signals,
                    a["trades"],
                    a["overnight_trades"],
                    a["winrate"],
                    a["factor"],
                    *[money(a[k]) for k in ("gross", "fee", "slip", "net", "dd")],
                    a["pct"],
                    *[money(m[c]["net"]) for c in ("stress", "delay", "combined", "reverse")],
                    money(a["ex3"]),
                    money(m["stress"]["ex3"]),
                    money(omit),
                    *[money(a["annual"][str(y)]) for y in range(2023, 2027)],
                    a["breach"],
                    int(eligible),
                    money(min((q["joint"] for q in bounds), default=None)),
                ]
            )
            for c, metric in m.items():
                scenarios.append(
                    [
                        *head,
                        SCENARIO[c],
                        metric["trades"],
                        *[money(metric[k]) for k in ("gross", "fee", "slip", "penalty", "net", "dd", "ex3")],
                        metric["breach"],
                    ]
                )
            for j, r in enumerate(book.orders, 1):
                t = r.priced
                trades.append(
                    [
                        *head,
                        j,
                        r.products[0],
                        r.months[0],
                        r.key,
                        *r.micro,
                        "多" if r.side == 1 else "空",
                        days[r.begin],
                        stamp(r.leg.start),
                        days[r.end],
                        stamp(r.leg.end),
                        EXIT[r.leg.reason],
                        *[
                            money(v)
                            for v in (
                                r.before,
                                r.cap,
                                r.risk,
                                sum(q[0] for q in r.leg.marks),
                                t.fee_in + t.fee_out,
                                t.slip_in + t.slip_out,
                                t.net,
                                r.before + t.net,
                            )
                        ],
                    ]
                )
    require(len(tables) == len(results) == 44, "POLICY_COUNT")
    publish(STUDY / "confirmation.json.gz", results, check)
    table(
        "confirmation",
        "账户 代码 规则 有信号天数 笔数 跨日 胜率% 盈利因子 毛额元 手续费元 滑点元 净额元 日末最大回撤元 收益率% 加压元 延迟元 延迟并加压元 反向元 去前三笔元 加压去前三笔元 去最佳年元 2023元 2024元 2025元 2026元 超限笔数 经济条件 1000项下界元",
        tables,
        check,
    )
    table(
        "confirmation-cases",
        "账户 代码 规则 情景 笔数 毛额元 手续费元 滑点元 薄量扣减元 净额元 日末最大回撤元 去前三笔元 超限笔数",
        scenarios,
        check,
    )
    table(
        "confirmation-trades",
        "账户 代码 规则 序号 成交品种 合约 时段 同向条数 估计同向 方向 入场交易日 入场北京时间 退出交易日 退出北京时间 原因 入场前权益元 预算元 风险估计元 毛额元 手续费元 滑点元 净额元 退出后权益元",
        trades,
        check,
    )
    print("diagnostics", len(tables), "scenarios", len(scenarios), "base fills", len(trades))


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    run(a.parse_args().check)
