"""The exact earlier weekly opportunities at six budgets. Closed medium receipts only."""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import product
from statistics import median

from spread_source import HERE, MEDIUM, PRODUCTS, NAMES, DAYS, START, TIERS, budget, require, publish, read, src
from spread_stability import file_buffer
from spread_labels import amount, percent
from spread_statistics import synchronized, WIDTHS
from medium_source import WEEK, STOPS, IDEAS, CASES, start, variant, month, outpath, YEARS
from medium_data import load
from medium_labels import TITLES, TYPES
from medium_statistics import gate
from medium_book import Outcome
from medium_eval import trades, sparse
from swing_book import Account, Fill, price, summary
from swing_paths import Result

SAMPLE = read(HERE / "budget-replay.json")
FAMILY = len(PRODUCTS) * len(IDEAS) * len(TIERS) * len(STOPS)
require(tuple(SAMPLE["tiers_cny"]) == TIERS and FAMILY == 1200 and all(outpath(y).is_file() for y in YEARS), "CLOSED")
OUTPUT = HERE / "medium-accounts.json.gz"
CHECKS = ("base", "stress")


def timeline(data, p, idea):
    """Only one market per book, without a cross-product tie break."""
    rows = []
    for i in range(start(p), len(DAYS)):
        if WEEK[i]:
            row = data.rows[i].get(p)
            side, fast = row.votes[idea] if row else (0, False)
            rows.append((i, row, side, fast))
    return rows


def replay(rows, p, idea, stop, tier, case):
    offset = start(p)
    days = DAYS[offset:]
    a = Account(p, "budget", case, days, [0] * len(days))
    flow = a.stages
    details = []
    locked = -1
    pos = STOPS.index(stop)
    for i, row, sign, fast in rows:
        flow.update(decisions=1, available=int(bool(row)), signals=int(bool(sign)), idle=int(bool(row) and not sign))
        if i <= locked:
            flow.update(occupied=1, held=int(bool(sign)))
            continue
        if not sign:
            continue
        cap = budget(tier, a.cash)
        risk, reserve = row.checks[pos]
        require(risk > 0 and reserve > 0 and sign in (-1, 1), "VALID_PLAN")
        if risk > cap:
            flow["budget"] += 1
            continue
        if reserve > a.cash:
            flow["capital"] += 1
            continue
        flow["conflicts"] += 0
        side = -sign if case == "reverse" else sign
        name = stop[0] + ("+" if side > 0 else "-") + variant(case, fast)
        path = row.paths[name]
        if isinstance(path, str):
            require(path in ("band", "empty"), "NO_PRICE")
            flow[path] += 1
            continue
        trace = Result(*path)
        paid = price(p, trace, "base" if case == "quarter" else case)
        locked = i + len(paid.pnl) - 1
        require(
            i <= locked < len(DAYS) and DAYS[i][:4] == DAYS[locked][:4] and trace.start_minute <= trace.end_minute,
            "RANGE",
        )
        require(row.symbol == month(p, i) and all(month(p, k) == row.symbol for k in range(i, locked)), "DELIVERY")
        require(-paid.net <= cap or trace.gap, "EXCESS")
        order = Fill(idea, side, row.symbol, i - offset, locked - offset, a.cash, cap, risk, reserve, trace, paid)
        a.orders.append(order)
        a.net[order.begin : order.end + 1] = paid.pnl
        a.cash += paid.net
        details.append((p, stop, fast, row.state, name))
        flow["trades"] += 1
    require(sum(a.net) == a.cash - START and len(a.orders) == flow["trades"], "CASH")
    require(
        flow["signals"] == sum(flow[q] for q in ("held", "budget", "capital", "band", "empty", "trades")), "ALL_SIGNALS"
    )
    return Outcome(a, summary(a), details, flow)


def contrast(first, next_book):
    require(first.days == next_book.days, "DATES")
    a, b = ({t.begin: t.priced.net for t in book.orders} for book in (first, next_book))
    require(all(a[k] == b[k] for k in a.keys() & b.keys()), "DIFFERENT_TRADE")
    added = [b[k] for k in b.keys() - a.keys()]
    lost = [a[k] for k in a.keys() - b.keys()]
    changes = added + [-v for v in lost]
    net = sum(changes)
    require(net == next_book.cash - first.cash and len(added) - len(lost) == len(b) - len(a), "DIFFERENCE")
    top = sorted((v for v in changes if v > 0), reverse=True)[:3]
    return dict(added=len(added), lost=len(lost), extra=sum(added), removed=sum(lost), net=net, ex3=net - sum(top))


def experiment(data, benchmark, pace):
    accounts = {}
    surviving = {}
    for p in PRODUCTS:
        for idea in IDEAS:
            timeline_p = timeline(data, p, idea)
            for stop in STOPS:
                tag = "/".join((p, idea, stop))
                ref = benchmark[tag]
                first = {}
                for tier in TIERS:
                    code = tag + "/" + str(tier)
                    metrics = {}
                    differences = {}
                    for case in CASES:
                        book = replay(timeline_p, p, idea, stop, tier, case)
                        metrics[case] = book.metric
                        if tier == 1000:
                            require(book.metric == ref["metrics"][case], "BASELINE_METRICS")
                            if case == "base":
                                require(trades(book) == ref["orders"], "BASELINE_ORDERS")
                            if case in ref["curves"]:
                                require(sparse(book) == ref["curves"][case], "BASELINE_CURVE")
                            if case in CHECKS:
                                first[case] = book.account
                        if case in CHECKS:
                            differences[case] = contrast(first[case], book.account)
                        if case == "base":
                            daily = [0] * start(p) + book.account.net
                    preliminary = gate(metrics, [])
                    if preliminary["economic"]:
                        surviving[code] = daily
                    accounts[code] = dict(metrics=metrics, change=differences, gate=preliminary, bounds=[])
                    if pace:
                        pace.pace()
        src.log("medium", p, len(accounts), "eligible before correction", len(surviving))
    require(len(accounts) == FAMILY, "GRID")
    for width in WIDTHS:
        levels = synchronized(surviving, width, family=FAMILY, wider=2000, pace=pace)
        for code, r in levels.items():
            accounts[code]["bounds"].append(r)
    for code in surviving:
        r = accounts[code]
        r["gate"] = gate(r["metrics"], r["bounds"])
    return accounts


INDICATORS = "signals held budget capital band empty trades breach stress_risk active gross positive both ex3 improve worse stress_improve benefit stable eligible final".split()
COUNTS = (
    "候选 持仓冲突 风险预算拦截 保证金拦截 价带拦截 无开盘 成交 实亏超限 加压实亏超限 有成交策略 毛正 基础正 基础加压均正 "
    "两情景去三大盈利均正 比千元提高 比千元降低 比千元基础加压均提高 增量两情景均去前三仍正 经济通过 1200校正通过 2000校正通过"
)


def flags(r):
    a, b = (r["metrics"][k] for k in CHECKS)
    da, db = (r["change"][k] for k in CHECKS)
    return [
        *(a["stages"].get(k, 0) for k in INDICATORS[:7]),
        a["breach"],
        b["breach"],
        int(a["trades"] > 0),
        int(a["gross"] > 0),
        int(a["net"] > 0),
        int(min(a["net"], b["net"]) > 0),
        int(min(a["ex3"], b["ex3"]) > 0),
        int(da["net"] > 0),
        int(da["net"] < 0),
        int(min(da["net"], db["net"]) > 0),
        int(min(da["ex3"], db["ex3"]) > 0),
        *(int(r["gate"][key]) for key in ("economic", "family", "strong")),
    ]


def tables(accounts):
    lead = "品种 代码 初始保护 预算比例 预算元"
    totals, tw = file_buffer(lead + " 策略数 " + COUNTS + " 成交账户净额中位元")
    extra = (
        " 毛额元 手续费元 滑点元 净额元 加压净额元 加压去前三元 日末最大回撤元 胜率% 盈利因子 "
        "新增成交 新增成交净额元 挤掉成交 挤掉成交净额元 净额变化元 加压变化元 变化去前三贡献元 加压变化去前三贡献元 "
        "2021净额元 2022净额元 2023净额元 2024净额元 2025净额元 2026净额元"
    )
    detail, dw = file_buffer(lead + " 规则 规则标识 " + COUNTS + extra)
    require(len(COUNTS.split()) == len(INDICATORS), "COLUMNS")
    census = {}
    for p, stop, tier in product((*PRODUCTS, "all"), STOPS, TIERS):
        codes = PRODUCTS if p == "all" else (p,)
        caption = [NAMES.get(p, "十品种计数"), p, TYPES[stop], percent(tier), tier]
        group = Counter()
        nets = []
        for u, idea in product(codes, IDEAS):
            r = accounts["/".join((u, idea, stop, str(tier)))]
            values = flags(r)
            group.update(dict(zip(INDICATORS, values, strict=True)))
            a, b = (r["metrics"][k] for k in CHECKS)
            da, db = (r["change"][k] for k in CHECKS)
            if a["trades"]:
                nets.append(a["net"])
            if p != "all":
                numbers = [a["gross"], a["fee"], a["slip"], a["net"], b["net"], b["ex3"], a["dd"]]
                cash = [da["net"], db["net"], da["ex3"], db["ex3"], *a["annual"].values()]
                row = [
                    *caption,
                    TITLES[idea],
                    idea,
                    *values,
                    *map(amount, numbers),
                    a["winrate"],
                    a["factor"],
                    da["added"],
                    amount(da["extra"]),
                    da["lost"],
                    amount(da["removed"]),
                    *map(amount, cash),
                ]
                require(len(row) == 7 + len(INDICATORS) + len(extra.split()), "DETAIL")
                dw.writerow(row)
        tw.writerow(
            [*caption, len(IDEAS) * len(codes), *[group[k] for k in INDICATORS], amount(median(nets)) if nets else ""]
        )
        if p == "all":
            require(group["signals"] == 5640, "ORIGINAL_SIGNALS")
            if tier == 1000:
                require(
                    (group["budget"], group["trades"]) == {"hour": (1973, 3007), "wide": (4542, 603)}[stop],
                    "ORIGINAL_BUDGET",
                )
            census[stop + "/" + str(tier)] = group
    return census, {"medium-tiers.csv": totals, "medium-rules.csv": detail}


def run(check=False):
    data = load()
    result = experiment(data, read(MEDIUM / "evaluation.json.gz")["primary"], src.Pacer())
    report, files = tables(result)
    publish(OUTPUT, dict(census=report, accounts=result), check)
    for path, buffer in files.items():
        publish(HERE / path, buffer.getvalue().encode("utf-8-sig"), check)
    print("medium tiers", len(result), "standalone economics", sum(r["stable"] for r in report.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
