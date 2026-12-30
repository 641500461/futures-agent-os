"""Render self-contained product pages and a shared-account comparison. No raw K lines, orders or secrets."""

from __future__ import annotations

import argparse
import csv
from decimal import Decimal
from html import escape
from rotation_rules import (
    HERE,
    DAYS,
    COMMON,
    PRODUCTS,
    CU,
    PP,
    HOG,
    RULES,
    NAMES,
    PROFILES,
    EQUAL,
    TIERS,
    YEARS,
    market,
    prior,
    src,
    publish,
    read,
    require,
    entry,
)
from rotation_walk import panel, SAVED, MODES
from rotation_eval import RESULT, replay, accounts, statistics, label, BOTH
from rotation_source import history
from rotation_exports import name, MODE, CASE, REASON, GROUPS, ORDER
from rotation_diagnostics import OUT as DETAILS
from rotation_breadth import OUT as SCOPE, GROUP, ORDERS, compete, replacement, concentration
from rotation_application import PLANS, schedule, plan
from focus_report import path_of, pack
from spread_account import metrics, identity
from spread_labels import weakest

TEMPLATE = HERE / "rotation.html.in"
PAGES = HERE / "products"
DISPLAY = (CU, HOG, PP, *PROFILES)
require(set(DISPLAY) == set(PRODUCTS) and len(DISPLAY) == len(PRODUCTS), "DISPLAY")
FIELDS = (
    "net gross fee slip dd dd_pct pct trades wins winrate factor annual after_year after_both ex3 breach"
    " exposed overnights gaps trough"
).split()

TEXT = {
    "B0": "早盘首小时突破昨高或昨低，最后 15 分钟没有逆向。前一日的 20 日收盘变异系数处于最近 40 个读数的最低 30%。",
    "B1": "满足收缩突破后，等价格回试昨日边界，再由一根顺向的 15 分钟 K 线收回突破侧。最晚 11:30 确认。",
    "B2": "不要求先有收缩。首小时突破后等待 15 分钟回踩确认，最晚到 11:30。",
    "T0": "10 时价格突破此前 20 日收盘价范围，相对昨收的方向与最后 15 分钟一致。",
    "T1": "20 日净位移占逐日绝对位移总和至少 30% 时看二十日突破，否则在前五日涨跌幅达到一个日波幅后看反转。两个分支共用一个仓位。",
    "L0": "只在每周首个交易日判断，周趋势、20 日价格变化、早盘首小时同向。错过不补。",
    "C0": "首小时方向突破昨日高低范围，最后 15 分钟没有逆向。无需收缩或回踩。",
    "C1": "首小时内先有一根 15 分钟收盘突破，再有回踩确认。10 时仍须满足普通突破。",
    "C2": "优先采用首小时内已经确认的回踩，否则等首小时之后的首次确认。",
    "C3": "在两时段回踩规则上增加此前 20 日收盘波动收缩条件。",
    "H0": "只执行趋势效率达到 30% 后的二十日突破。",
    "H1": "只在趋势效率低于 30% 时执行五日大幅波动后的反向收复。",
    "H2": "20 日趋势和已完成周线同向时只做同向趋势突破，其他时候看五日反转。",
    "H3": "强趋势时做二十日突破。其他时候等价格短暂穿过过去 20 个收盘价的边界后回到区间一侧。",
    "P0": "主力减后月的月差、20 日价格变化、已完成周趋势和首小时同向，且五日月差变化不反向。",
    "P1": "月差与周线条件不变，把最长持有期从 12 个后续交易日延长至 20 日。",
    "P2": "延长持有期，并要求此前五日中至少四天的收盘月差与信号方向一致。",
    "P3": "只在每周首个交易日执行月差与周线规则，持有上限为 20 个后续交易日。",
    "P4": "月差与周线同向，但此前五日中同向收盘月差不足四天，检验新状态。",
    "P5": "在延长持有的月差与周线规则上再要求 20 日月差变化同向。",
    "walk": "每年只根据本品种先前年度表现，在事先确定的预算下选择一条规则。没有合格规则时全年空仓。",
    "peers": "排除本品种，仅从其余九个品种的往年表现中选通用规则。至少五个品种支持才采用，采用 0.50% 预算。",
}
FILTER = {
    "crop": "限 3 至 5 月及 9 至 11 月",
    "volume": "早盘成交量至少是上一日对应时段的 1.2 倍",
    "late": "夜盘最后一小时同向",
    "weekly": "已完成周趋势同向",
    "participation": "五日持仓增加且早盘放量",
    "micro": "昨日尾盘一分钟及五分钟方向合计同向",
    "weekturn": "上周方向一致且早盘放量",
}


def names_for(p):
    out = {k: [name(p, k), v[1], TEXT.get(k, "")] for k, v in RULES[p].items()}
    if p in PROFILES:
        original, filter_key, _ = PROFILES[p]
        out["X"][2] = f"沿用{out[original][0]}，另要求{FILTER[filter_key]}。"
    for k, s in MODE.items():
        out[k] = [s, None, TEXT[k]]
    return out


def terms(p):
    fee, rate, shock = market.costs(p)
    charges = src.COSTS[p.upper()]["parameters"]["fees"]

    def fee_name(v):
        k = Decimal(v["value"])
        if v["basis"] == "CNY_PER_LOT":
            return f"{k.normalize():f} 元/手"
        require(v["basis"] == "NOTIONAL_RATE", "FEE_TYPE")
        return f"成交额 × {(k * 10000).normalize():f}‱"

    schedule = [fee_name(charges[k]) for k in ("open", "close_yesterday", "close_today")]
    steps = sorted({market.grid(p, d) / 100 for d in DAYS if prior.lots(p, d)[0]})
    return dict(mult=fee.mult, margin=rate / 100, fees=schedule, shock=shock, steps=steps)


def rolls(p):
    with (HERE / "rolls.csv").open(encoding="utf-8-sig") as f:
        return [row[1:] for row in csv.reader(f) if row[0] == NAMES[p]]


def basic(m):
    return {k: m[k] for k in FIELDS}


def gate(row):
    return dict(
        passed=row["screen"]["full"],
        economic=row["screen"]["prior_economic"],
        reasons=list(dict.fromkeys(REASON[k] for k in row["screen"]["failed"])),
        bounds=[weakest(row, k) for k in ("low", "corrected", "joint")],
    )


class Records:
    def __init__(self):
        self.index = {}
        self.entries = []

    def add(self, detail):
        sig = prior.encode(detail)
        if sig not in self.index:
            self.index[sig] = len(self.entries)
            self.entries.append(detail)
        return self.index[sig]


def inventory(p, x, tag, v, records, case, later):
    logs = []
    book = replay(x, p, tag, case, later, logs)
    ref = v["recent" if later else "metrics"][case]
    require(all(val == ref[k] for k, val in metrics(book).items()), "REPORT_ACCOUNT")
    first = len(DAYS) - len(book.days)
    trades = []
    for t in book.orders:
        i = first + t.begin
        signal = x.tables[t.key][i]
        trace = path_of(t)
        require(t.leg.start == market.minute(DAYS[i], entry(signal["cut"])), "TRADE_CLOCK")
        trace.update(cut=signal["cut"], day=i)
        require(t.priced.net == trace["trace"][-1][-1] - sum(trace["costs"][case]), "NET_DETAIL")
        trades.append([records.add(trace), t.key, t.cap, t.before, t.priced.net])
    require(len(logs) == book.signals and sum(q[-1] for q in trades) == ref["net"], "TRADE_COUNT")
    return dict(
        **basic(ref),
        start=first,
        tradesList=trades,
        signals=ref["signals"],
        held=ref["held"],
        stages=ref["stages"],
        rolling=ref["rolling"],
    )


def panel_data(p, x, results, detail, choices, pace):
    records = Records()
    views = {}
    for tag in accounts(p):
        row = results[p][tag]
        content = {}
        for c in BOTH:
            content[c] = inventory(p, x, tag, row, records, c, False)
            if tag not in MODES:
                content["recent_" + c] = inventory(p, x, tag, row, records, c, True)
        tests = {CASE[k]: [v["net"], v["trades"], v["breach"]] for k, v in row["metrics"].items() if k != "legging"}
        views[tag] = dict(
            code=row["key"],
            limit=row["tier"],
            views=content,
            tests=tests,
            exclusion=detail["excluded"][p][tag],
            **gate(row),
        )
        pace.pace()
    extra = {}
    if p == CU:
        extra["phases"] = detail["phases"]
        extra["timing"] = {
            k: {c: {v: basic(stage["metrics"]) for v, stage in group["shifts"].items()} for c, group in z.items()}
            for k, z in detail["timing"].items()
        }
    if p == HOG:
        extra["switching"] = detail["regimes"]
    if p == PP:
        extra["holding"] = detail["holding"]
    return dict(
        symbol=p,
        title=NAMES[p],
        focus=label(p),
        order=accounts(p),
        definitions=names_for(p),
        views=views,
        ledger=records.entries,
        choice={year: v[p] for year, v in choices.items()},
        costs=terms(p),
        rolls=rolls(p),
        extra=extra,
        **metadata(),
    )


def metadata():
    return dict(
        products=DISPLAY,
        labels=NAMES,
        dates=DAYS,
        years=YEARS,
        capital=prior.START,
        task="ARCH-008",
        decision="pure_script",
        source="TqSdk 3.10.2",
        promotion=False,
    )


def sparse(book):
    offset = len(DAYS) - len(book.days)
    require(tuple(DAYS[offset:]) == tuple(book.days), "PLOT_OFFSET")
    return [[j + offset, v] for j, v in enumerate(book.net) if v]


def multi_rule(x, pace):
    """Use the exact instrument budgets on the comparison chart. Check against exported account rows."""
    results = {}
    changes = {}
    with (HERE / "watchlist.csv").open(encoding="utf-8-sig") as f:
        refs = {(r["方法"], r["排序"], r["范围"], r["成本"]): r for r in csv.DictReader(f)}
    for mode, caption in PLANS.items():
        results[mode], changes[mode] = {}, {}
        panels = {p: schedule(x[p], p, mode, plan(p, mode) if mode == "walk" else None)[0] for p in PRODUCTS}
        for order in ORDERS:
            pools = {g: {} for g in GROUP}
            delta = {}
            for c, ct in (("base", "基础"), ("stress", "加压")):
                books = {}
                for g, members in GROUP.items():
                    a, usage = compete(panels, members, mode, order, c, limits=TIERS)
                    m = {**a.metric, **concentration(a)}
                    ref = refs[caption, ORDER[order], GROUPS[g], ct]
                    require(
                        int(ref["成交"]) == len(a.orders)
                        and Decimal(ref["净额元"]) * 100 == m["net"]
                        and Decimal(ref["日末回撤元"]) * 100 == m["dd"],
                        "WATCHLIST_CHART",
                    )
                    pools[g][c] = dict(**basic(m), daily=sparse(a), contributions=usage["net"], count=usage["executed"])
                    books[g] = a
                delta[c] = replacement(books["focus"], books["all"])
                pace.pace()
            results[mode][order] = pools
            changes[mode][order] = delta
    return results, changes


def main_data(x, results, breadth, detail, pace):
    pooled = {}
    markets = {}
    for p in DISPLAY:
        markets[p] = {}
        for k in (*COMMON, "primary", *MODES):
            tag = identity(k, EQUAL) if k in COMMON else label(p) if k == "primary" else k
            row = results[p][tag]
            markets[p][k] = dict(
                label=name(p, row["key"]),
                **{c: basic(row["metrics"][c]) for c in BOTH},
                tier=row["tier"],
                tag=tag,
                **gate(row),
            )
    for k in COMMON:
        pooled[k] = {}
        for mode in ORDERS:
            pooled[k][mode] = {}
            for g, pool in GROUP.items():
                ref = breadth["pooled"][k][mode][g]
                content = gate(ref)
                for c in BOTH:
                    a, usage = compete(x, pool, k, mode, c)
                    m = ref["metrics"][c]
                    require(all(m[t] == v for t, v in a.metric.items()), "CAPITAL_REPORT")
                    content[c] = dict(**basic(m), daily=sparse(a), contributions=usage["net"], count=usage["executed"])
                pooled[k][mode][g] = content
                pace.pace()
    extra, changes = multi_rule(x, pace)
    return dict(
        symbol=None,
        custom=list(PLANS),
        title="三品种与十品种",
        summary=statistics(q for r in results.values() for q in r.values()),
        markets=markets,
        pooled={**pooled, **extra},
        changes={**breadth["changes"], **changes},
        omission=detail["omission"],
        enumeration=read(HERE / "universe.json.gz")["results"],
        rules={
            **{k: RULES[CU][k][0] for k in COMMON},
            "fixed": "分品种固定规则",
            "recent": "分品种固定规则 · 2023 年起",
            "walk": "分品种逐年选择 · 2023 年起",
        },
        order=list(COMMON),
        groups=GROUPS,
        priority=ORDER,
        **metadata(),
    )


def write(path, title, body, check):
    source = TEMPLATE.read_text()
    require(source.count("@@TITLE@@") == source.count("@@JSON@@") == 1, "TOKENS")
    packed = pack(body)
    html = source.replace("@@TITLE@@", escape(title)).replace("@@JSON@@", packed)
    require(
        not any(s in html for s in ("fetch(", "https://", "http://", "XMLHttpRequest", "WebSocket", "@@JSON@@")),
        "OFFLINE",
    )
    publish(path, html.encode("utf-8"), check)
    publish(
        path.with_name(
            path.name.replace("-report.html", "-result.json").replace("report.html", "overview-result.json")
        ),
        (packed + "\n").encode("utf-8"),
        check,
    )


def run(check=False):
    rows = history()
    x = {p: panel(rows, p) for p in PRODUCTS}
    meta = read(RESULT)["products"]
    detail = read(DETAILS)
    breadth = read(SCOPE)
    choices = {str(y): read(SAVED / f"{y}.json.gz")["choices"] for y in YEARS[2:]}
    pace = src.Pacer()
    for p in DISPLAY:
        body = panel_data(p, x[p], meta, detail, choices, pace)
        write(PAGES / (p + "-report.html"), NAMES[p] + " · 波段复核", body, check)
        print(p, len(body["views"]), "accounts", len(body["ledger"]), "entries")
    write(HERE / "report.html", "三品种与十品种 · 多周期策略复核", main_data(x, meta, breadth, detail, pace), check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
