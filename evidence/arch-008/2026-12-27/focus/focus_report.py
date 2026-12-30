"""Offline research reports for the three authorized market comparisons. Payloads hold derived amounts only."""

from __future__ import annotations

import argparse
import csv
from html import escape
from decimal import Decimal
from itertools import accumulate
import json

from focus_rules import (
    HERE,
    HOG,
    PP,
    CU,
    labels,
    PRODUCTS,
    PLAN,
    YEARS,
    DAYS,
    TIERS,
    market,
    src,
    source,
    require,
    read,
    publish,
)
from focus_walk import panel, load_until
from focus_eval import BOTH, RESULT
from focus_tables import FLAGS, CASES_ZH, EXIT, WALK, replay, selected, CONTROLS, EXTRA
from focus_shared import OUTPUT as SHARED
from focus_miss import OUTPUT as OMIT, LABELS
from focus_timing import OUTPUT as TIMING
from cashbook import price
from focus_delivery import OUT as DELIVERIES

TEMPLATE = HERE / "focus.html.in"
FOCUS = {HOG: "H1-10000", PP: "F3-1500", CU: "C5-10000"}
MEASURES = (
    "signals held trades annual net winrate factor pct fee slip gross dd dd_pct trough "
    "breach intraday_over worst ex3 after_year after_both best_year long_net short_net gaps rolling stages"
).split()
NOTES = {
    HOG: (
        "20 日突破的主要收益来自早期",
        "最早两个年度贡献了接近九成净收益。2023 年起独立重算仍然盈利，但扣掉三笔最大盈利后转亏。季节性对照仅使用当时已有的完整月份。",
    ),
    PP: (
        "月差减少了换手，增益集中在少数机会",
        "在价格与周线同向时，增加月差条件减少了成交。排除三笔最大的有利变化后，收益优势消失。这里仅交易主力，后月合约只提供信号。",
    ),
    CU: (
        "压缩后突破的盈利依赖入场时点",
        "C5 在 1% 研究预算下是唯一满足本轮经济条件的组合。统计检验仍未通过。它来自全组比较，原先指定的重点对照是 C1 的 0.5% 档。",
    ),
}
EXPLAIN = {
    HOG: [
        "10 时相对昨收的方向与最后 15 分钟相同。",
        "早盘延续，向同一方向突破过去 20 个收盘价的范围。",
        "早盘延续，20 日变动和已完成的周线趋势同向。",
        "60 日及 20 日同向、5 日逆向，早盘恢复至 5 日均价的趋势一侧。",
        "20 日反向，5 日同向，早盘突破过去 10 个收盘价的范围。",
        "20 日与 5 日同向，5 日变动幅度至少达到 20 日的一半，早盘突破昨日区间。",
    ],
    PP: [
        "过去 20 日与日盘首小时同向，主力与后月资料均可用。",
        "价格趋势和已完成的周线趋势同向。",
        "价格趋势与主力减后月的价差符号一致，近 5 日价差变动未反向。",
        "价格、周线、月差同向，5 日价差变动未反向。",
        "当前价差和此前 5 日中至少 4 日价差与价格趋势同向。",
        "过去 5 日及 20 日的价差变动都与价格趋势同向。",
    ],
    CU: [
        "首小时突破昨日高低区间，最后 15 分钟没有逆向。",
        "普通突破，且昨日高低振幅为近 7 日最小，允许并列。",
        "普通突破，且 10 时持仓量高于昨日收盘。",
        "普通突破，同时满足七日窄幅和增仓。",
        "普通突破，且近 3 日平均真实波幅不超过之前 17 日均值的 80%。",
        "普通突破，且过去 20 个收盘价的变异系数在最近 40 个窗口中排在最低 30%，并列取较差名次。",
    ],
}


def simple(data, fields):
    return {k: data[k] for k in fields}


def path_of(t):
    leg = t.leg
    fees = {}
    for mode in BOTH:
        priced = price(leg, mode)
        fees[mode] = [priced.fee_in, priced.fee_out, priced.slip_in, priced.slip_out]
    cash = list(accumulate(sum(m) for m in leg.marks))
    trace = []
    for ix, (lo, v, hi, u, last) in enumerate(leg.trace):
        require(leg.start <= min(lo, hi) <= max(lo, hi) <= last <= leg.end and v <= cash[ix] <= u, "INTRADAY")
        trace.append([lo, v, hi, u, last, cash[ix]])
    require(len(cash) == len(trace) and trace[-1][4] == leg.end, "EXIT_STAMP")
    return dict(
        contract=t.months[0],
        side=t.side,
        risk=t.risk,
        margin=leg.margin,
        reserve=t.reserve,
        gap=leg.gap,
        start=leg.start,
        end=leg.end,
        reason=EXIT[leg.reason],
        costs=fees,
        trace=trace,
    )


def account_view(x, picks, row, ledger, case, recent):
    m = row["recent" if recent else "metrics"][case]
    book, _ = replay(x, picks, row, case, recent)
    offset = len(DAYS) - len(book.days)
    fills = []
    for t in book.orders:
        i = offset + t.begin
        detail = path_of(t)
        require(detail == ledger.setdefault(str(i), detail), "REUSE_TRADE")
        require(t.priced.net == detail["trace"][-1][-1] - sum(detail["costs"][case]), "DETAIL_NET")
        fills.append([i, t.cap])
    return dict(**simple(m, MEASURES), fills=fills, start=offset)


def components(product):
    mult, rate, shock = market.costs(product)
    require(shock == 2, "COST_SCENARIO")
    return dict(
        mult=mult.mult,
        margin=rate / 100,
        tick=market.grid(product, DAYS[-1]) / 100,
        fee={
            HOG: "开仓、平仓各按成交额的万分之二",
            PP: "开仓、平仓各 1 元／手",
            CU: "开仓、平昨各万分之零点五，平今万分之一",
        }[product],
    )


def rolls(p):
    with (HERE / "rolls.csv").open(encoding="utf-8-sig") as file:
        return [row[1:] for row in csv.reader(file) if row[0] == market.NAMES[p]]


def capsule(meta):
    return dict(
        net=meta["net"],
        dd=meta["dd"],
        pct=meta["pct"],
        dd_pct=meta["dd_pct"],
        trades=meta["trades"],
        breach=meta["breach"],
        annual=meta["annual"],
        after_both=meta["after_both"],
        ex3=meta["ex3"],
        after_year=meta["after_year"],
    )


def shared():
    result = read(SHARED)
    return dict(
        ranges=result["ranges"],
        orders={
            name: {
                mode: dict(
                    **capsule(b["metrics"][mode]),
                    conflict=b["metrics"][mode]["conflict"],
                    excluding=b["metrics"][mode]["excluding"],
                )
                for mode in BOTH
            }
            for name, b in result["books"].items()
        },
    )


def spec(p):
    spec = labels(p)
    summary = {
        k: [spec[k][0], v]
        for k, v in zip(
            spec, [*EXPLAIN[p], "满足该品种的基础条件，且编号 1 至 5 的规则中至少三条同时满足。"], strict=True
        )
    }
    summary[WALK] = ["逐年选择", "每年只根据此前已结束的年份选择规则和预算。2023 年以 100 万元开始，权益跨年延续。"]
    return summary


def controls(row):
    return {
        mode: {
            case: dict(
                **{k: r[k]["net"] for k in ("signal", "sell", "buy", "parent")},
                direction=r["direction"]["tail"],
                filter=r["filter"]["tail"],
            )
            for case, r in row[mode]["scenarios"].items()
        }
        for mode in ("metrics", "recent")
    }


def flags(row):
    return dict(
        economic=row["grade"]["economic"],
        passed=row["grade"]["passes"],
        failed=[FLAGS[v] for v in row["grade"]["failed"]],
        blocks=row["blocks"],
    )


def board(scores, coverage):
    return [
        dict(
            symbol=p,
            title=market.NAMES[p],
            focus=FOCUS[p],
            anchor=g["anchor"],
            notes=NOTES[p],
            specs=spec(p),
            cost=components(p),
            coverage=coverage[p],
            rolls=len(rolls(p)),
            accounts={
                tag: dict(
                    **flags(g["accounts"][tag]),
                    **{
                        period: {mode: capsule(g["accounts"][tag][period][mode]) for mode in BOTH}
                        for period in ("metrics", "recent")
                    },
                )
                for tag in dict.fromkeys([FOCUS[p], g["anchor"], WALK])
            },
        )
        for p, g in [(p, scores[p]) for p in (CU, PP, HOG)]
    ]


def budget_table(p):
    out = {}
    with (HERE / "budget.csv").open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["品种"] != market.NAMES[p]:
                continue
            key = r["编号"] + "-" + ("base" if r["成本"] == "基础" else "stress")
            out.setdefault(key, []).append(
                [
                    r["低档"],
                    r["高档"],
                    int(r["新增"]),
                    int(r["挤掉"]),
                    *[
                        int(Decimal(r[k]) * 100)
                        for k in ("净增量元", "2026之前元", "2026增量元", "去前三项元", "回撤变化元")
                    ],
                ]
            )
    require(len(out) == 14 and all(len(rows) == 5 for rows in out.values()), "TIERS")
    return out


def minute(timing):
    out = {}
    for tier, bundle in timing["profiles"].items():
        out[tier] = {}
        for c, r in bundle.items():
            values = []
            for snap in r["clocks"]:
                missed = [t["day"] for t in snap["rows"] if t["kind"] == "missed"]
                values.append(
                    dict(**simple(snap, ["time", "net", "annual", "breach", "trades", "dd", "effects"]), missing=missed)
                )
            out[tier][c] = dict(summary=r["summary"], points=values)
    return out


def catalogue(x, g, pace):
    picks = selected(g)
    ledger = {}
    accounts = {}
    for tag, row in g["accounts"].items():
        fields = dict(key=row["key"], tier=row["tier"], **flags(row))
        fields["scenarios"] = {
            CASES_ZH[k]: simple(q, ["trades", "net", "dd", "breach"]) for k, q in row["metrics"].items()
        }
        for period in ("metrics", "recent"):
            if tag == WALK and period == "recent":
                continue
            fields[period] = {c: account_view(x, picks, row, ledger, c, period == "recent") for c in BOTH}
        accounts[tag] = fields
        if pace:
            pace.pace()
    return accounts, ledger


def omissions(reps, p):
    out = {}
    deliveries = read(DELIVERIES)
    for r in reps:
        if r["p"] != p:
            continue
        name = "-".join([r["tag"], r["year"], r["case"]])
        out[name] = dict(
            groups=deliveries[name]["groups"],
            whole=deliveries[name]["blocks"],
            three=r["three"],
            joint=r["joint"],
            trials=r["trials"],
            one={
                u["day"]: [u["net"], u["new"], u["lost"], u["secondary"], u["annual"][u["day"][:4]]]
                for u in r["singles"]
            },
        )
    return out


def product(p, meta, group, extra, probes, omits, timing, x, pace):
    accounts, ledger = catalogue(x, group, pace)
    comparisons = {}
    for tag, r in group["pairs"].items():
        comparisons[tag] = dict(
            **simple(r, ("parent", "child", "tier", "case", "kept", "contribution", "foregone", "delta", "ex3")),
            added=len(r["added"]),
            removed=len(r["removed"]),
        )
    control = {group["anchor"]: controls(probes[p])}
    if p == CU:
        for tier, z in timing["controls"].items():
            control["C5-" + tier] = controls(z)
    info = {k: v for k, v in meta.items() if k != "accounts"}
    return dict(
        **info,
        accounts=accounts,
        differences=budget_table(p),
        ledger=ledger,
        comparisons=comparisons,
        choices=group["choices"],
        dates=DAYS,
        omission=omissions(omits, p),
        experiments=LABELS,
        rollsList=rolls(p),
        charges=extra["tariffs"][p],
        controls=control,
        calendar=extra["calendar"]["scenarios"] if p == HOG else None,
        minute=minute(timing) if p == CU else None,
    )


def overview(group):
    rows = [q for data in group.values() for q in data["accounts"].values()]
    return dict(
        tests=len(rows),
        traded=sum(q["metrics"]["base"]["trades"] > 0 for q in rows),
        positive=sum(q["metrics"]["base"]["net"] > 0 for q in rows),
        pressure=sum(min(q["metrics"][c]["net"] for c in BOTH) > 0 for q in rows),
        less=sum(min(q["metrics"][c][f] for c in BOTH for f in ("after_year", "ex3")) > 0 for q in rows),
        both=sum(min(q["metrics"][c]["after_both"] for c in BOTH) > 0 for q in rows),
        economic=sum(q["grade"]["economic"] for q in rows),
        pass_count=sum(q["grade"]["passes"] for q in rows),
    )


def pack(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).replace(
        "<", r"\u003c"
    )


def page(template, dest, title, body, check):
    require(template.count("@@TITLE@@") == template.count("@@JSON@@") == 1, "MARKERS")
    html = template.replace("@@TITLE@@", escape(title)).replace("@@JSON@@", pack(body))
    publish(dest, html.encode(), check)


def run(check=False, preview=False):
    from focus_rules import WORK

    root = WORK / "preview" if preview else HERE
    lookup = read(RESULT)["products"]
    stats = overview(lookup)
    template = TEMPLATE.read_text()
    extra = read(EXTRA)
    probes = read(CONTROLS)
    omits = read(OMIT)
    timing = read(TIMING)
    history = load_until(YEARS[-1] + 1)
    meta = board(lookup, read(HERE / "collection.json")["coverage"])
    common = dict(
        mode=PLAN["mode"],
        source="TqSdk 3.10.2",
        promotion=False,
        research=True,
        task=PLAN["task"],
        money="CNY fen",
        initial=source.START,
        tiers=TIERS,
        first=DAYS[0],
        last=DAYS[-1],
        stats=stats,
        links={p: market.NAMES[p] for p in PRODUCTS},
    )
    clock = minute(timing)
    summary = dict(**common, board=meta, minute=clock, shared=shared(), symbol=None)
    page(template, root / "report.html", "三品种多周期回测", summary, check)
    pace = src.Pacer()
    for q in meta:
        p = q["symbol"]
        result = dict(**common, **product(p, q, lookup[p], extra, probes, omits, timing, panel(history, p), pace))
        path = root / "products" / p
        # A compact machine-readable counterpart with the identical data, including the intraday drilldown.
        publish(path.with_name(p + "-result.json"), (pack(result) + "\n").encode(), check)
        page(template, path.with_name(p + "-report.html"), q["title"] + " · 策略复核", result, check)
        print(p, len(result["accounts"]), "accounts", len(result["ledger"]), "traces")
    print(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--preview", action="store_true")
    options = parser.parse_args()
    run(options.check, options.preview)
