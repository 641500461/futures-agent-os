"""Explore a prior-year excess-loss buffer without changing the original studies or any runtime limit."""

from __future__ import annotations
import argparse
from types import SimpleNamespace

from session_source import STUDY, PRODUCTS, NAMES, NAMES_BY_SLOT, prior, read, publish, require, stamp
from session_ledger import FIXED, arm, books_for, tape
from session_paths import unpack
from session_reconcile import account
from session_labels import money, SCENARIO, EXIT
from session_confirmation import table
from cashbook import TRACK, Account, Record, price

PLAN = read(STUDY / "carry-plan.json")
PROFILES = PLAN["profiles"]
LABELS = dict(zip(PROFILES, ("原波段", "预留不足放弃", "不足则日内或放弃"), strict=True))


def paid(p, days, i, obj, flat, case):
    leg = unpack(p, days, i, obj, 4 * int(flat) + int(case in ("delay", "combined")))
    if isinstance(leg, str):
        require(leg in ("empty", "band"), "NO_EXIT")
        return leg
    a = SimpleNamespace(**leg)
    return a, price(a, case)


def buffer(p, rows, slot, year):
    days = [r[0] for r in rows]
    require(days and days == sorted(set(days)) and int(days[-1][:4]) < year, "FUTURE_EXCESS")
    hits = []
    for i, (_, _, _, slots) in enumerate(rows):
        if not (trigger := slots[slot]):
            continue
        excess = []
        for sign in set(v for v in trigger[0] if v):
            obj = arm(trigger, sign)
            for case in TRACK:
                a = paid(p, days, i, obj, False, case)
                if isinstance(a, str):
                    continue
                path, v = a
                require(int(path.through[:4]) < year and path.through[:4] == days[i][:4], "LATE_MARK")
                excess.append(max(0, -v.net - obj[0]))
        if excess:
            hits.append(max(excess))
    return len(hits), max(hits) if len(hits) >= 30 else None


def decide(risk, reserve, cash, extra, mode, slot):
    require(mode in PROFILES and (extra is None or extra >= 0), "INVALID_PROFILE")
    cap = prior.limit(cash)
    if risk > cap:
        return "budget"
    if reserve > cash:
        return "capital"
    if mode == "original_swing" or (extra is not None and risk + extra <= cap):
        return "swing"
    if mode == "reserve_or_day" and slot < 2:
        return "day"
    return "reserved"


def replay(p, rows, rule, amount, mode, case):
    require(case in TRACK and rule in FIXED and not rule.flat, "REPLAY_SCOPE")
    days = [r[0] for r in rows]
    result = Account(days, [0] * len(days))
    busy = -1
    for i, (d, s, _, slots) in enumerate(rows):
        if i <= busy:
            result.stages["occupied"] += 1
            continue
        item = slots[rule.slot]
        sign = item[0][rule.rule] if item else None
        if not sign:
            result.stages["idle" if sign == 0 else "unavailable"] += 1
            continue
        obj = arm(item, sign)
        cash = result.cash
        extra = amount[d[:4]]
        decision = decide(obj[0], obj[1], cash, extra, mode, rule.slot)
        if decision not in ("day", "swing"):
            result.stages[decision] += 1
            continue
        filled = paid(p, days, i, obj, decision == "day", case)
        if isinstance(filled, str):
            result.stages[filled] += 1
            continue
        leg, v = filled
        busy = i + len(v.pnl) - 1
        require(i <= busy < len(days) and days[busy] == leg.through and d[:4] == leg.through[:4], "DATE_WINDOW")
        require(not result.orders or result.orders[-1].leg.end < leg.start, "OVERLAP")
        require(decision != "day" or i == busy, "DAY_CLOSE")
        cap = prior.limit(cash)
        guard = extra if decision == "swing" and mode != "original_swing" else 0
        require(guard is not None and obj[0] + guard <= cap, "BUFFER_CHECK")
        result.orders.append(
            Record(rule.tag, sign, (p,), (s,), i, busy, cash, cap, obj[0], obj[1], leg, v, [decision, guard])
        )
        result.net[i : busy + 1] = v.pnl
        result.cash += v.net
        result.stages["trades"] += 1
    require(result.cash == prior.START + sum(result.net), "BUFFER_CASH")
    return result


def run(check=False):
    outputs = {}
    fees = []
    effects = []
    orders = []
    for p in PRODUCTS:
        data = tape(p)
        current = [r for r in data if r[0][:4] >= "2023"]
        amounts = {}
        for slot in range(3):
            values = {}
            for y in range(2023, 2027):
                n, extra = buffer(p, [r for r in data if r[0][:4] < str(y)], slot, y)
                values[str(y)] = extra
                fees.append([NAMES[p], p, NAMES_BY_SLOT[slot], y, n, money(extra) if extra is not None else "样本不足"])
            amounts[slot] = values
        group = {}
        for rule in (r for r in FIXED if not r.flat):
            baseline, _ = books_for(p, current, rule, cases=TRACK)
            head = [NAMES[p], p, rule.tag, NAMES_BY_SLOT[rule.slot], rule.text(p)[0]]
            modes = {}
            for mode in PROFILES:
                values = {}
                for case in TRACK:
                    b = replay(p, current, rule, amounts[rule.slot], mode, case)
                    account(p, case, b)
                    m = b.metric
                    if mode == "original_swing":
                        require(m == baseline[case].metric and b.net == baseline[case].net, "CARRY_REFERENCE")
                    if rule.slot == 2 and mode == "reserve_or_day":
                        require(m == modes["reserve_or_skip"][case]["metrics"], "CLOSE_STYLE")
                    replacements = sum(int(t.micro[0] == "day") for t in b.orders)
                    values[case] = dict(metrics=m, substituted=replacements)
                    effects.append(
                        [
                            *head,
                            LABELS[mode],
                            SCENARIO[case],
                            b.stages["budget"],
                            b.stages["reserved"],
                            m["trades"],
                            replacements,
                            m["overnight_trades"],
                            m["breach"],
                            money(m["excess"]),
                            *[money(m[k]) for k in ("gross", "fee", "slip", "net", "dd", "ex3")],
                            *[money(m["annual"][str(y)]) for y in range(2023, 2027)],
                        ]
                    )
                    if case == "base":
                        for j, t in enumerate(b.orders, 1):
                            v = t.priced
                            orders.append(
                                [
                                    *head,
                                    LABELS[mode],
                                    j,
                                    t.months[0],
                                    "多" if t.side == 1 else "空",
                                    "日内" if t.micro[0] == "day" else "波段",
                                    b.days[t.begin],
                                    stamp(t.leg.start),
                                    b.days[t.end],
                                    stamp(t.leg.end),
                                    EXIT[t.leg.reason],
                                    *[
                                        money(n)
                                        for n in (
                                            t.before,
                                            t.cap,
                                            t.risk,
                                            t.micro[1],
                                            sum(map(sum, t.leg.marks)),
                                            v.fee_in + v.fee_out,
                                            v.slip_in + v.slip_out,
                                            v.net,
                                            t.before + v.net,
                                        )
                                    ],
                                ]
                            )
                modes[mode] = values
            group[rule.tag] = modes
        outputs[p] = group
    require(len(effects) == 720 and len(fees) == 120, "CARRY_SCOPE")
    publish(STUDY / "carry.json.gz", outputs, check)
    table("carry-rates", "品种 代码 时段 年 既往有匹配的日期数 增量预留元", fees, check)
    table(
        "carry-effect",
        "品种 代码 规则 时段 名称 方案 情景 原风险超预算 预留不足跳过 笔数 改日内笔数 跨日笔数 超限笔数 超出金额元 毛额元 手续费元 滑点元 净额元 日末最大回撤元 去前三笔元 2023元 2024元 2025元 2026元",
        effects,
        check,
    )
    table(
        "carry-trades",
        "品种 代码 规则 时段 名称 方案 序号 合约 方向 采用期限 入场交易日 入场北京时间 退出交易日 退出北京时间 原因 入场前权益元 预算元 风险估计元 实际增量预留元 毛额元 手续费元 滑点元 净额元 退出后权益元",
        orders,
        check,
    )
    print("carry cases", len(effects), "budgets", len(fees), "base trades", len(orders))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
