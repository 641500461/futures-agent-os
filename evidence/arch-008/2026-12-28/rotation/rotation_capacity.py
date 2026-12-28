"""Post-hoc capacity diagnostic. Never use a second opening in a day or count released cash early."""

from __future__ import annotations

import argparse
from collections import Counter
from types import SimpleNamespace

from rotation_rules import HERE, COMMON, EQUAL, TIERS, PRODUCTS, YEARS, source, read, require, publish, src
from rotation_application import PLANS, schedule
from rotation_source import history
from rotation_walk import panel, plan
from rotation_breadth import GROUP, ORDERS, BOTH, compete, record, replacement, concentration
from rotation_exports import Tables, COST, GROUPS, ORDER, PERF, A, performance, amount
from spread_account import reprice
from cashbook import Account, Record
from focus_audit import priced

DESIGN = read(HERE / "capacity-plan.json")
MODES = (*COMMON, *PLANS)
require(tuple(DESIGN["specifications"]) == MODES, "SCOPE")
ROW = "规则 排序 成本 范围 同时品种上限"
SCHEMA = {
    "capacity": ROW
    + " "
    + PERF
    + " 双持仓日 计划风险峰值元 平均每日计划风险元 预留峰值元 合计保证金压力不足日 持有风险高于当日上限日 组合风险限制日 同品种占仓日 持仓已满日 入场剩余额度超限笔数 去最好年再去三笔元 "
    + A,
    "capacity-change": "规则 排序 成本 同时品种上限 十减三成交变化 十减三净额变化元 其余品种新增净额元 原三种补位净额元 被替代净额元 十减三日末回撤变化元 十减三单笔超限变化",
}


def limits(mode):
    if mode in COMMON:
        return {p: EQUAL for p in PRODUCTS}, EQUAL
    require(mode in PLANS, "FAMILY")
    return TIERS, 10000


def inputs(panels, mode):
    if mode in COMMON:
        return panels
    return {p: schedule(row, p, mode, plan(p, mode) if mode == "walk" else None)[0] for p, row in panels.items()}


def select(events, occupied, mode, order, count, equity):
    """Return a symbol or a single rejection reason before opening any future path."""
    require(order in ORDERS and count in (1, 2) and len(occupied) <= count and equity > 0, "SELECTION")
    if not events:
        return "idle"
    if len(occupied) == count:
        return "full"
    choices = {p: v for p, v in events.items() if p not in occupied}
    if not choices:
        return "same"
    by_product, total = limits(mode)
    fits = {p: v for p, v in choices.items() if v["risk"] <= source.budget(by_product[p], equity)}
    if not fits:
        return "budget"
    used = sum(a.risk for a in occupied.values())
    free = source.budget(total, equity) - used
    candidates = {p: v for p, v in fits.items() if v["risk"] <= free}
    if not candidates:
        return "residual"
    margin = equity - sum(a.reserve for a in occupied.values())
    available = [p for p, v in candidates.items() if v["reserve"] <= margin]
    if not available:
        return "capital"
    return min(available, key=lambda p: (events[p]["cut"], (1 if order == "small" else -1) * events[p]["risk"], p))


def run_book(panels, markets, mode, order, cost, count):
    by_product, total = limits(mode)
    days = panels[markets[0]].days
    require(cost in BOTH and all(panels[p].days == days for p in markets), "DATES")
    b = Account(days, [0] * len(days))
    held = {}
    stats = Counter()
    for i, d in enumerate(days):
        held = {p: a for p, a in held.items() if a.end >= i}
        events = {p: v for p in markets if (v := panels[p].tables[mode][i])}
        code = select(events, held, mode, order, count, b.cash)
        cap = source.budget(total, b.cash)
        committed = sum(a.risk for a in held.values())
        stats["over"] += int(committed > cap)
        if code in events:
            p = code
            event = events[p]
            raw = event["paths"]["base"]
            if isinstance(raw, str):
                require(raw in ("band", "empty"), "QUOTE")
                code = raw
            else:
                leg = SimpleNamespace(**raw)
                receipt = reprice(leg, cost)
                j = i + len(receipt.pnl) - 1
                own = source.budget(by_product[p], b.cash)
                require(
                    i <= j < len(days)
                    and days[j] == leg.through
                    and d[:4] == days[j][:4]
                    and p not in held
                    and event["products"] == [p]
                    and event["risk"] <= min(own, cap - committed),
                    "PLANNED_RISK",
                )
                item = Record(
                    mode,
                    event["side"],
                    (p,),
                    tuple(event["months"]),
                    i,
                    j,
                    b.cash,
                    own,
                    event["risk"],
                    event["reserve"],
                    leg,
                    receipt,
                    None,
                )
                held[p] = item
                b.orders.append(item)
                stats["breach_left"] += int(-receipt.net > min(own, cap - committed))
                code = "trades"
        b.stages[code] += 1
        # Post only today's movements. Neither future gains nor the current exit can fund an opening.
        b.net[i] = sum(a.priced.pnl[i - a.begin] for a in held.values())
        b.cash += b.net[i]
        risk = sum(a.risk for a in held.values())
        stats["dual"] += int(len(held) == 2)
        stats["peak"] = max(stats["peak"], risk)
        stats["total"] += risk
        stats["reserve"] = max(stats["reserve"], sum(a.reserve for a in held.values()))
        # Peak margins are a posterior diagnostic and never decide whether an order can be placed.
        stats["margin_shortfall"] += int(sum(a.leg.margin for a in held.values()) > min(b.cash, b.cash - b.net[i]))
    require(b.stages["trades"] == len(b.orders) and len(held) <= count and b.metric["net"] == sum(b.net), "SLOT_COUNTS")
    return b, stats


def audit(panels, markets, mode, order, cost, count, b):
    """Second path from the day ledger. Rebuild reservations and arbitrate without the primary selector."""
    money = source.START
    pnl = [0] * len(b.days)
    future = [{} for _ in b.days]
    filled = {t.begin: t for t in b.orders}
    require(len(filled) == len(b.orders), "MULTIPLE_ATTEMPTS")
    cap = 5000 if mode in COMMON else 10000
    for i, d in enumerate(b.days):
        occupied = future[i]
        committed = sum(v[0] for v in occupied.values())
        reserved = sum(v[1] for v in occupied.values())
        maximum = min(money, source.START) * cap // 1000000
        can = []
        if len(occupied) < count:
            for p in markets:
                if p in occupied:
                    continue
                e = panels[p].tables[mode][i]
                limit = min(money, source.START) * (5000 if mode in COMMON else TIERS[p]) // 1000000
                if e and e["reserve"] + reserved <= money and e["risk"] + committed <= maximum and e["risk"] <= limit:
                    can.append((p, e, limit))
        if can:
            first = min(v[1]["cut"] for v in can)
            tied = [v for v in can if v[1]["cut"] == first]
            risk = (max if order == "large" else min)(v[1]["risk"] for v in tied)
            p, e, own = min((v for v in tied if v[1]["risk"] == risk), key=lambda u: u[0])
            v = priced(e, cost)
            if not isinstance(v, str):
                t = filled.get(i)
                require(
                    t is not None
                    and t.before == money
                    and t.products == (p,)
                    and t.cap == own
                    and t.risk == e["risk"]
                    and list(t.months) == e["months"]
                    and t.side == e["side"]
                    and t.reserve == e["reserve"]
                    and t.priced.pnl == v["net"]
                    and b.days[t.end] == v["end"],
                    "ALLOCATED",
                )
                for j, delta in enumerate(v["net"], start=i):
                    require(p not in future[j] and len(future[j]) < count, "OVERLAP")
                    future[j][p] = (e["risk"], e["reserve"])
                    pnl[j] += delta
            else:
                require(i not in filled, "REPLACEMENT")
        else:
            require(i not in filled, "UNFUNDED")
        money += pnl[i]
    require(money == b.cash and pnl == b.net, "MIXED_BALANCE")
    if count == 1:
        control, _ = compete(panels, markets, mode, order, cost, limits=TIERS if mode in PLANS else None)
        require(control.cash == b.cash and control.net == b.net and record(control) == record(b), "ORIGINAL_BOOK")
    return len(filled)


def summarize(t, head, g, count, b, stats):
    marks = b.metric
    t.put(
        "capacity",
        *head,
        GROUPS[g],
        count,
        *performance(marks),
        stats["dual"],
        amount(stats["peak"]),
        amount(stats["total"] / len(b.days)),
        amount(stats["reserve"]),
        stats["margin_shortfall"],
        stats["over"],
        b.stages["residual"],
        b.stages["same"],
        b.stages["full"],
        stats["breach_left"],
        amount(concentration(b)["after_both"]),
        *[amount(marks["annual"].get(str(y))) for y in YEARS],
    )


def run(check=False):
    rows = history()
    base = {p: panel(rows, p) for p in PRODUCTS}
    pace = src.Pacer()
    t = Tables(SCHEMA)
    scores = {}
    checks = Counter()
    for mode in MODES:
        x = inputs(base, mode)
        for order in ORDERS:
            for cost in BOTH:
                for count in (1, 2):
                    head = mode, ORDER[order], COST[cost]
                    group = {}
                    for g, markets in GROUP.items():
                        b, z = run_book(x, markets, mode, order, cost, count)
                        checked = audit(x, markets, mode, order, cost, count, b)
                        checks["fills"] += checked
                        checks["books"] += 1
                        checks["calendar_days"] += len(b.days)
                        summarize(t, head, g, count, b, z)
                        scores["/".join((mode, order, cost, str(count), g))] = dict(
                            start=b.days[0],
                            stages=b.stages,
                            stats=z,
                            positions=record(b),
                            daily=[[j, v] for j, v in enumerate(b.net) if v],
                        )
                        group[g] = b
                    a, b = group["focus"], group["all"]
                    diff = replacement(a, b)
                    t.put(
                        "capacity-change",
                        *head,
                        count,
                        len(b.orders) - len(a.orders),
                        *[amount(diff[k]) for k in ("delta", "extra", "subsequent_focus", "displaced")],
                        amount(b.metric["dd"] - a.metric["dd"]),
                        b.metric["breach"] - a.metric["breach"],
                    )
                    pace.pace()
    require(
        len(scores) == checks["books"] == t.counts["capacity"] == 216 and t.counts["capacity-change"] == 72,
        "DESIGN_SIZE",
    )
    for k, f in t.buffers.items():
        publish(HERE / (k + ".csv"), f.getvalue().encode("utf-8-sig"), check)
    publish(HERE / "capacity.json.gz", dict(checked=checks, books=scores), check)
    print("capacity", dict(checks))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
