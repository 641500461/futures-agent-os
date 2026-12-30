"""Product specific rules on shared capital and alternative dated fee scenarios. No new rules."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from rotation_rules import HERE, PRIMARY, TIERS, PRODUCTS, PP, NAMES, YEARS, src, read, require, publish
from rotation_walk import panel, plan
from rotation_breadth import GROUP, ORDERS, BOTH, compete, replacement, record, concentration
from rotation_eval import RESULT, replay, label as primary_label, accounts
from rotation_source import history
from rotation_exports import Tables, PERF, COST, ORDER, GROUPS, A, SIDES, EXIT, stamp, amount, money, performance
from spread_account import Panel
from focus_sensitivity import adjusted, cost_effect

PLANS = {"fixed": "固定规则", "recent": "固定规则2023重启", "walk": "本品种逐年选择"}
SPEC = read(HERE / "application-plan.json")
require(
    tuple(SPEC["rules"]) == tuple(PLANS)
    and tuple(SPEC["costs"]) == BOTH
    and tuple(SPEC["groups"]) == tuple(GROUP)
    and tuple(SPEC["order"]) == ORDERS,
    "DESIGN",
)
COMMON = "方法 排序 成本"
BOOK = COMMON + " 范围"
SCHEMA = {
    "watchlist": BOOK + " " + PERF + " 去最好年元 去最好年再去三笔元 竞争日数 交易品种数 " + A,
    "watchlist-trades": BOOK
    + " 品种 合约 规则 方向 入场交易日 时间 出场交易日 平仓时间 原因 权益元 预算元 计划风险元 手续费元 滑点元 净额元",
    "watchlist-flow": BOOK
    + " 区间 交易日 可判断日 有信号日 单品种触发日 多品种触发日 占仓略过日 仅因预算未通过日 保证金不足日 超价带日 无量日 成交 已覆盖周 有信号周 成交周 最长连续未开仓交易日",
    "watchlist-markets": BOOK + " 品种 成交 净额元",
    "watchlist-changes": COMMON
    + " 共同交易 放弃笔数 放弃净额元 新增笔数 新增七品种笔数 新增七品种净额元 后续新增三品种净额元 十减三净变化元 回撤变化元 超限变化",
    "dated": "品种 账户 成本 原净额元 对照净额元 变化元 原交易直接影响元 资金路径影响元 变费笔数 新增笔数 减少笔数 对照成交 对照去三笔元 对照回撤元 对照超限",
}


def schedule(inputs, p, mode, choices=None):
    require(mode in PLANS and (mode == "walk") == bool(choices), "PLAN_KIND")
    dates, events, keys = [], [], []
    for i, d in enumerate(inputs.days):
        y = int(d[:4])
        if mode != "fixed" and y not in YEARS[2:]:
            continue
        dates.append(d)
        choice = choices[y] if choices else (PRIMARY.get(p, "X"), TIERS[p])
        if choice is None:
            keys.append(None)
            events.append(None)
        else:
            key, limit = choice
            require(limit == TIERS[p], "PRODUCT_RISK")
            keys.append(key)
            events.append(inputs.tables[key][i])
    return Panel(tuple(dates), {mode: tuple(events)}), tuple(keys)


def compare_singleton(inputs, p, mode, single, c):
    tag = "walk" if mode == "walk" else primary_label(p)
    a = replay(inputs, p, tag, c, mode == "recent")
    b, _ = compete({p: single}, (p,), mode, "small", c, limits=TIERS)
    require(a.days == b.days and a.net == b.net and record(a) == record(b) and a.cash == b.cash, "MATCH_SINGLES")


def write_book(t, head, group, markets, book, usage, keys):
    metric = book.metric
    scores = concentration(book)
    t.put(
        "watchlist",
        *head,
        *performance(metric),
        *money(scores, "after_year after_both"),
        usage.get("collisions", 0),
        len(usage["executed"]),
        *[amount(metric["annual"][str(y)]) if str(y) in metric["annual"] else "" for y in YEARS],
    )
    require(set(usage["executed"]) <= set(markets) == set(GROUP[group]), "COVERAGE")
    for p in markets:
        t.put("watchlist-markets", *head, NAMES[p], usage["executed"][p], amount(usage["net"][p]))
    for i, j, p, s, side, before, cap, risk, start, end, why, net, fee, slip in record(book):
        key = keys[p][i]
        require(key and risk <= cap, "UNSCHEDULED")
        t.put(
            "watchlist-trades",
            *head,
            NAMES[p],
            s,
            key,
            SIDES[side],
            book.days[i],
            stamp(start),
            book.days[j],
            stamp(end),
            EXIT[why],
            *[amount(v) for v in (before, cap, risk, fee, slip, net)],
        )


def flow(x, markets, mode, order, book):
    """One classification per signal day. Reconcile occupied days and choice without using future prices."""
    tally = Counter()
    groups = {}
    orders = {o.begin: o for o in book.orders}
    occupied = -1
    cash = 100000000
    for i, d in enumerate(book.days):
        week = date.fromisoformat(d).isocalendar()[:2]
        plans = {p: x[p].tables[mode][i] for p in markets}
        ready = any(v is not None for v in plans.values())
        live = {p: v for p, v in plans.items() if v}
        status = "idle"
        if live:
            if i <= occupied:
                status = "held"
            else:
                allowed = {p: e for p, e in live.items() if e["risk"] <= min(100000000, cash) * TIERS[p] // 1000000}
                picks = [p for p, v in allowed.items() if v["reserve"] <= cash]
                status = "budget" if not allowed else "capital"
                if picks:
                    earliest = min(live[p]["cut"] for p in picks)
                    tied = [p for p in picks if live[p]["cut"] == earliest]
                    best = (min if order == "small" else max)(live[p]["risk"] for p in tied)
                    selected = min(p for p in tied if live[p]["risk"] == best)
                    leg = live[selected]["paths"]["base"]
                    if isinstance(leg, str):
                        require(leg in ("band", "empty"), "MISSED")
                        status = leg
                    else:
                        require(
                            i in orders and orders[i].products == (selected,) and orders[i].before == cash, "CHOSEN"
                        )
                        status = "filled"
                        occupied = orders[i].end
        require((status == "filled") == (i in orders), "FILL_STATE")
        for label in ("全期", d[:4]):
            z = groups.setdefault(label, dict(counts=Counter(), weeks=set(), signals=set(), filled=set()))
            n = z["counts"]
            n["sessions"] += 1
            n["ready"] += int(ready)
            n["signal"] += int(bool(live))
            n["single"] += int(len(live) == 1)
            n["multiple"] += int(len(live) > 1)
            n[status] += 1
            n["idle_run"] = 0 if status == "filled" else n["idle_run"] + 1
            n["longest"] = max(n["longest"], n["idle_run"])
            z["weeks"].add(week)
            if live:
                z["signals"].add(week)
            if status == "filled":
                z["filled"].add(week)
        tally[status] += 1
        cash += book.net[i]
    require(
        cash == book.cash
        and tally["budget"] + tally["capital"] == book.stages["unfunded"]
        and all(tally[k] == book.stages[k] for k in ("band", "empty")),
        "FLOW_AUDIT",
    )
    for z in groups.values():
        n = z["counts"]
        reasons = ("held", "budget", "capital", "band", "empty", "filled")
        require(n["signal"] == sum(n[k] for k in reasons) == n["multiple"] + n["single"], "SIGNAL_DAYS")
    return groups


def write_flow(t, head, groups):
    for label, z in groups.items():
        n = z["counts"]
        t.put(
            "watchlist-flow",
            *head,
            label,
            *[n[k] for k in "sessions ready signal single multiple held budget capital band empty filled".split()],
            *[len(z[k]) for k in ("weeks", "signals", "filled")],
            n["longest"],
        )


def portfolio(t, inputs, mode, pace):
    x, keys = {}, {}
    for p in PRODUCTS:
        policy = plan(p, mode) if mode == "walk" else None
        x[p], keys[p] = schedule(inputs[p], p, mode, policy)
        for c in BOTH:
            compare_singleton(inputs[p], p, mode, x[p], c)
        pace.pace()
    for order in ORDERS:
        for c in BOTH:
            head = PLANS[mode], ORDER[order], COST[c]
            books = {}
            for group, markets in GROUP.items():
                b, usage = compete(x, markets, mode, order, c, limits=TIERS)
                write_book(t, (*head, GROUPS[group]), group, markets, b, usage, keys)
                write_flow(t, (*head, GROUPS[group]), flow(x, markets, mode, order, b))
                books[group] = b
            a, b = books["focus"], books["all"]
            diff = replacement(a, b)
            t.put(
                "watchlist-changes",
                *head,
                diff["kept"],
                diff["lost"],
                amount(diff["displaced"]),
                diff["added"],
                diff["outside"],
                *money(diff, "extra subsequent_focus delta"),
                amount(b.metric["dd"] - a.metric["dd"]),
                b.metric["breach"] - a.metric["breach"],
            )
            pace.pace()


def fees(t, inputs, results, pace):
    for p in PRIMARY:
        x = inputs[p]
        other = Panel(
            x.days,
            {
                k: tuple(adjusted(p, d, e) for d, e in zip(x.days, entries, strict=True))
                for k, entries in x.tables.items()
            },
        )
        for tag in accounts(p):
            for c in BOTH:
                a = replay(x, p, tag, c)
                require(a.metric["net"] == results[p][tag]["metrics"][c]["net"], "FEE_REFERENCE")
                if p == PP:
                    require(all(r.months[0][-2:] in ("01", "05", "09") for r in a.orders), "MONTH")
                b = replay(other, p, tag, c)
                m = cost_effect(p, a, b, c)
                t.put(
                    "dated",
                    NAMES[p],
                    tag,
                    COST[c],
                    *money(m, "original altered delta fixed balance"),
                    m["changed"],
                    m["added"],
                    m["removed"],
                    m["trades"],
                    *money(m, "ex3 dd"),
                    m["breaches"],
                )
            pace.pace()


def run(check=False):
    rows = history()
    inputs = {p: panel(rows, p) for p in PRODUCTS}
    pace = src.Pacer()
    tables = Tables(SCHEMA)
    for mode in PLANS:
        portfolio(tables, inputs, mode, pace)
    fees(tables, inputs, read(RESULT)["products"], pace)
    require(
        tables.counts["watchlist"] == 36
        and tables.counts["watchlist-markets"] == 240
        and tables.counts["dated"] == 2 * sum(len(accounts(p)) for p in PRIMARY),
        "REPORT",
    )
    for k, t in tables.buffers.items():
        publish(HERE / (k + ".csv"), t.getvalue().encode("utf-8-sig"), check)
    publish(HERE / "application.json", tables.counts, check)
    print("Matched watchlists", dict(tables.counts))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
