"""Post-screen diagnostics. A single portfolio never combines multiple after-the-fact product winners."""

from __future__ import annotations
import argparse
from collections import Counter
from statistics import median
from swing_base import (
    HERE,
    CASES,
    PRODUCTS,
    YEARS,
    SCOPES,
    NAMES,
    START,
    read,
    require,
    publish,
    limit,
    lots,
    dates,
    costs,
    src,
)
from swing_tape import read_product
from swing_book import price, summary, Account, Fill, opening, operate, stamp
from swing_paths import Result, event_id
from swing_rules import RULES, POOLS
from swing_eval import EVALUATION, MIX, paths, get_studies
from swing_statistics import EXTRA, lower_bound
from swing_fit import schedule_of
from swing_labels import label, MODE, SCENARIOS, REASONS
from swing_export import cash, csvbytes
from structure_book import EXPANDED

OUTPUT = HERE / "capital-study.json"
ORDERS = {"project": "项目顺序", "lower": "低事前风险优先"}
METRICS = (
    "trades",
    "net",
    "gross",
    "fee",
    "slip",
    "dd",
    "ex3",
    "pct",
    "breach",
    "margin_call",
    "factor",
    "winrate",
    "annual",
    "counts",
    "stages",
)


def proposal_risk(p, records):
    signals = [(r.date, k, r.checks[RULES[k][0]][0]) for r in records for k in r.side]
    values = sorted(v for d, k, v in signals)
    dates = {d for d, _, _ in signals}
    allowed = {d for d, k, v in signals if v <= 100000}
    return dict(
        signals=len(values),
        days=len(dates),
        within=sum(v <= 100000 for v in values),
        dates_within=len(allowed),
        minimum=min(values, default=None),
        median=median(values) if values else None,
        first_quartile=values[(len(values) - 1) // 4] if values else None,
        short_minimum=min(r.checks["short"][0] for r in records if r.ready),
    )


def periods(b, start):
    deals = [x for x in b.orders if b.days[x.begin] >= str(start)]
    bymonth = Counter()
    net = long = cost = slip = gross = 0
    for v in deals:
        bymonth[v.month] += v.priced.net
        net += v.priced.net
        gross += sum(v.leg.marks)
        cost += v.priced.fee_in + v.priced.fee_out
        slip += v.priced.slip_in + v.priced.slip_out
        if v.side > 0:
            long += v.priced.net
    wins = sorted([v.priced.net for v in deals if v.priced.net > 0], reverse=True)
    paid = costs(b.product)[0]
    ticks = None
    if all(x[0] == "CNY_PER_LOT" for x in (paid.start, paid.today, paid.old)) and deals:
        ticks = [gross - cost - k * slip for k in range(1, 7)]
        require(ticks[0] == net, "SLIP_LEVEL")
    best = max(bymonth, key=bymonth.get, default=None)
    return dict(
        start=start,
        net=net,
        trades=len(deals),
        long=long,
        short=net - long,
        wins=len(wins),
        multi_day=sum(t.begin != t.end for t in deals),
        long_trades=sum(t.side == 1 for t in deals),
        last_exit=b.days[deals[-1].end] if deals else None,
        months=len(bymonth),
        positive_months=sum(a > 0 for a in bymonth.values()),
        best=best,
        other=net - max(0, max(bymonth.values(), default=0)),
        ex3=net - sum(wins[:3]),
        gross=gross,
        fee=cost,
        slip=slip,
        ticks=ticks,
    )


def candidates(p, records, ev, frozen):
    sample = ev["results"]["budget"][p]["trials"]
    out = {}
    for k in POOLS[p]:
        item = sample[k]
        if not item["gate"]["pre"]:
            continue
        b = operate(p, records, k, "budget")
        choice = schedule_of(p, "budget", "own", frozen)
        selected = sorted(y for y, v in choice.items() if v == k)
        follow = operate(p, [r for r in records if r.year >= min(choice)], choice, "budget")
        base = periods(b, 2021)
        require(
            base["net"] == item["metrics"]["base"]["net"] and base["ex3"] == item["metrics"]["base"]["ex3"],
            "FOCUS_LEDGER",
        )
        out[k] = dict(
            all=base,
            recent=periods(b, 2025),
            selected=selected,
            same_until_end=all(choice[y] == k for y in choice if selected and y >= selected[0]) if selected else None,
            sequence=periods(follow, selected[0]) if selected else None,
        )
    return out


def correction(p, records, ev, frozen):
    out = []
    for q in SCOPES:
        for k, v in ev["results"][q][p]["trials"].items():
            if not v.get("gate", {}).get("pre"):
                continue
            book = paths(p, records, k, q, frozen)["base"]
            seed = [20261223, PRODUCTS.index(p), SCOPES.index(q), (POOLS[p] + EXTRA).index(k)]
            for prior in v["bounds"]:
                w = prior["width"]
                inc = lower_bound(book.net, w, seed + [w], EXPANDED)
                require(inc["low"] == prior["low"] and inc["corrected"] <= prior["joint"], "INVERTED_CORRECTION")
                out.append([p, q, k, w, prior["low"], prior["joint"], inc["corrected"]])
    return out


def opportunities(current, day, selections, mode):
    """Use only completed factors, opening schedule, stressed protection and funding before ranking."""
    intent = []
    for rank, p in enumerate(PRODUCTS):
        r = current[p].get(day)
        if not r or not r.ready:
            continue
        key = selections[p].get(r.year)
        if not key:
            continue
        horizon, side = opening(p, r, key)
        if side:
            risk, reserve = r.checks[horizon]
            # All participating night sessions start at 21:00, all day-only sessions at 09:00.
            slot = 0 if lots(p, day)[1] > 225 else 1
            priority = rank if mode == "project" else risk
            intent.append((slot, priority, rank, p, key, horizon, side, risk, reserve))
    return sorted(intent)


def account(current, days, selections, mode, case):
    require(mode in ORDERS and case in CASES, "DIAGNOSTIC_INPUT")
    held = -1
    result = Account("all", "budget", case, days, [0] * len(days))
    skipped = Counter()
    variant = "delay" if case == "combined" else case if case in ("delay", "shorter", "longer") else "base"
    for i, d in enumerate(days):
        proposals = opportunities(current, d, selections, mode)
        skipped["signals"] += len(proposals)
        if i <= held:
            skipped["occupied"] += len(proposals)
            result.stages["occupied"] += 1
            continue
        outcome = "idle"
        for j, (_, _, _, p, key, horizon, side, risk, reserve) in enumerate(proposals):
            cap = limit(result.cash)
            if risk > cap or reserve > result.cash:
                outcome = "budget" if risk > cap else "capital"
                skipped[outcome] += 1
                continue
            direction = side if case != "reverse" else -side
            row = current[p][d]
            rec = row.paths[event_id(horizon, direction, variant)]
            if isinstance(rec, str):
                require(rec in ("empty", "band"), "DROPPED_EXPOSURE")
                outcome = rec
                skipped[rec] += 1
                continue
            leg = Result(*rec)
            held = i + len(leg.marks) - 1
            require(held < len(days) and d[:4] == days[held][:4] and days[held] in current[p], "SHARED_DATE")
            require(not result.orders or leg.start_minute > result.orders[-1].leg.end_minute, "DOUBLE_POSITION")
            priced = price(p, leg, case)
            require(priced.net >= -cap or leg.gap, "SHARED_BREACH")
            result.orders.append(
                Fill(key, direction, row.symbol, i, held, result.cash, cap, risk, reserve, leg, priced)
            )
            result.net[i : held + 1] = priced.pnl
            outcome = "trades"
            skipped["trades"] += 1
            skipped["same_date"] += len(proposals) - j - 1
            result.cash += priced.net
            break
        result.stages[outcome] += 1
    require(
        skipped["signals"] * 2 == sum(skipped.values()) and sum(result.stages.values()) == len(days), "SHARED_FILTER"
    )
    require(result.cash == START + sum(result.net), "SHARED_NET")
    return result, dict(skipped)


def shared(frames, frozen, pace):
    days = dates()[0]
    current = {p: {r.date: r for r in group} for p, group in frames.items()}
    data = {}
    rows = [
        [
            "方法",
            "顺序",
            "情景",
            "初始元",
            "笔数",
            "胜率%",
            "盈利因子",
            "毛额元",
            "手续费元",
            "滑点元",
            "薄量扣减元",
            "净额元",
            "日末回撤元",
            "收益率%",
            "超限",
            "保证金缺口",
            "去前三笔元",
            "持仓冲突",
            "同日未选",
            "预算拦截",
            *map(str, YEARS),
        ]
    ]
    receipts = [
        [
            "方法",
            "顺序",
            "品种",
            "规则",
            "合约",
            "方向",
            "开仓交易日",
            "开仓时间",
            "平仓交易日",
            "平仓时间",
            "退出原因",
            "跳空",
            "事前风险元",
            "上限元",
            "开仓前权益元",
            "毛额元",
            "手续费元",
            "滑点元",
            "净额元",
            "退出后权益元",
        ]
    ]
    for method in MIX:
        selection = {
            p: schedule_of(p, "budget", method, frozen) if method != "consensus" else dict.fromkeys(YEARS, method)
            for p in PRODUCTS
        }
        dateset = [d for d in days if int(d[:4]) >= min(selection[PRODUCTS[0]])]
        data[method] = {}
        for mode in ORDERS:
            data[method][mode] = {}
            for c in CASES:
                b, stages = account(current, dateset, selection, mode, c)
                a = summary(b)
                note = {k: a[k] for k in METRICS}
                note["signals"] = stages
                data[method][mode][c] = note
                rows.append(
                    [
                        label(method),
                        ORDERS[mode],
                        SCENARIOS[c],
                        cash(START),
                        a["trades"],
                        a["winrate"],
                        a["factor"],
                        *[cash(a[k]) for k in ("gross", "fee", "slip", "penalty", "net", "dd")],
                        a["pct"],
                        a["breach"],
                        a["margin_call"],
                        cash(a["ex3"]),
                        *[stages.get(k, 0) for k in ("occupied", "same_date", "budget")],
                        *[cash(a["annual"].get(str(y))) for y in YEARS],
                    ]
                )
                if c == "base":
                    for v in b.orders:
                        p = next(z for z in PRODUCTS if v.month.startswith(z))
                        leg = v.leg
                        cost = v.priced
                        receipts.append(
                            [
                                label(method),
                                ORDERS[mode],
                                NAMES[p],
                                label(v.rule),
                                v.month,
                                "多" if v.side == 1 else "空",
                                b.days[v.begin],
                                stamp(leg.start_minute),
                                b.days[v.end],
                                stamp(leg.end_minute),
                                REASONS[leg.reason],
                                leg.gap,
                                *[
                                    cash(x)
                                    for x in (
                                        v.risk,
                                        v.cap,
                                        v.before,
                                        sum(leg.marks),
                                        cost.fee_in + cost.fee_out,
                                        cost.slip_in + cost.slip_out,
                                        cost.net,
                                        v.before + cost.net,
                                    )
                                ],
                            ]
                        )
                pace.pace()
    return data, rows, receipts


def run(check=False):
    ev = read(EVALUATION)
    studies = get_studies()
    focus = {}
    caps = {}
    bounds = []
    pace = src.Pacer()
    risks = [
        [
            "品种",
            "代码",
            "方向信号",
            "有信号交易日",
            "符合硬上限信号",
            "符合硬上限日期",
            "信号最低风险元",
            "风险下四分位元",
            "信号风险中位数元",
            "短波段最低风险元",
        ]
    ]
    frames = {}
    for p in PRODUCTS:
        records = read_product(p)
        frames[p] = records
        caps[p] = risk = proposal_risk(p, records)
        risks.append(
            [
                NAMES[p],
                p,
                risk["signals"],
                risk["days"],
                risk["within"],
                risk["dates_within"],
                *[cash(risk[k]) for k in ("minimum", "first_quartile", "median", "short_minimum")],
            ]
        )
        focus[p] = candidates(p, records, ev, studies)
        bounds.extend(correction(p, records, ev, studies))
        pace.pace()
    correction_table = [["品种", "口径", "方法", "区块长度", "单项下界元", "300项同时下界元", "330项同时下界元"]]
    for p, q, k, w, *values in bounds:
        correction_table.append([NAMES[p], MODE[q], label(k), w, *map(cash, values)])
    grouped, rows, trades = shared(frames, studies, pace)
    publish(OUTPUT, dict(focus=focus, risks=caps, shared=grouped, bounds=bounds, promotion=False), check)
    for k, table in [("single", rows), ("single-trades", trades), ("risk", risks), ("correction", correction_table)]:
        publish(HERE / f"{k}.csv", csvbytes(table), check)
    print(dict(cases=len(rows) - 1, tickets=len(trades) - 1, prior_comparisons=len(bounds) // 2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
