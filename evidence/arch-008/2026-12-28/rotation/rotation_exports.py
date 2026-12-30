"""Offline tables. Keep zero-trade accounts, all benchmark variants and every skipped session."""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from io import StringIO

from rotation_rules import (
    HERE,
    PRODUCTS,
    NAMES,
    HOG,
    PP,
    CU,
    TIERS,
    RULES,
    DAYS,
    YEARS,
    COMMON,
    META,
    src,
    market,
    prior,
    publish,
    read,
    require,
    entry,
)
from rotation_walk import panel, SAVED, MODES
from rotation_source import history, unpack
from rotation_eval import RESULT, accounts, replay, PAIRED
from rotation_diagnostics import OUT as CHECKS
from rotation_breadth import OUT as BREADTH, GROUP, ORDERS, FAMILY
from spread_account import metrics
from spread_labels import amount, percent, weakest, FAIL, EXIT
from focus_tables import SCHEMA as PREVIOUS, performance, trades, PERF, K, COST, CASES_ZH, SIDES, REASONS, money
from focus_eval import BOTH, CASES
from swing_book import stamp

MODE = {"walk": "本品种逐年选择", "peers": "其他九品种逐年选择"}
REASON = {
    **FAIL,
    "legging": "单腿基础净额非正",
    "legging_risk": "单腿风险超限",
    "separate": "去掉最好一年或三笔最大盈利未过",
    "both": "先去最好一年再去三笔未过",
    "delay": "下一可交易的15分钟开盘净额非正",
}
CASE = {**CASES_ZH, "delay": "下一可交易的15分钟开盘"}
GROUPS = {"focus": "重点三品种", "other": "其余七品种", "all": "十品种"}
ORDER = {"small": "计划风险从低到高", "large": "计划风险从高到低"}
A = " ".join(f"{y}年元" for y in YEARS)
TAGS = " 单项下界元 本组下界元 扩大校正下界元"
PASSED = " 基础经济条件 加集中度条件 完整通过 未通过原因"
G = "规则 规则名 排序 范围"
M = "品种 代码"
S = "品种 账户 成本"
SCHEMA = {
    "summary": K
    + " 信号 占仓拦截 预算拦截 资金拦截 超价带 无量 "
    + PERF
    + " 加压后元 加压去三笔元 去最好年元 加压去最好年元 去最好年再去三笔元 加压同剔元 2023起重算元"
    + TAGS
    + PASSED,
    "annual": K + " 成本 年份 成交 上半年元 下半年元 净额元",
    "cases": K + " 情景 " + PERF + " 跳空 占用交易日 隔夜数",
    "recent": K + " 成本 " + PERF + " 去最好年元 同时剔除元",
    "windows": S + " 连续252日区间数 正值区间数 最弱元 开始 结束 去最好季度元 去最好年份元",
    "delivery": S + " 剔除年份 其余年份前三个正贡献合约 直接扣除后元 重算成交 重算净额元 重算超限",
    "choices": M
    + " 年份 选择方法 截止日 训练天数 选择 规则 通过的本品种规则数 所选规则通过的其他品种数 通过门槛的排序",
    "pairs": M
    + " 父规则 对照规则 预算 成本 成交变化 毛额变化元 费用滑点变化元 净增量元 回撤变化元 相同 改时点 改方向 改出场或净额 新增 消失 去三项元 去最好年元 "
    + A
    + TAGS,
    "effects": "品种 父规则 对照规则 成本 日期 变化 原净额元 新净额元 增量元",
    "trades": PREVIOUS["trades"],
    "coverage": M
    + " 起始 末日 主力合约 换月次数 后月合约 主力日数 主力5分钟根数 主力15分钟根数 无量5分钟根数 后月5分钟根数 后月无量5分钟根数 可判断日 首个判断日 最后判断日 独立计划数",
    "rolls": "品种 交易日 旧主力 新主力 旧后月 新后月",
    "triggers": M + " 日期 主力 后月 可用性 状态 当天触发规则",
    "signals": M + " 交易日 主力 规则 方向 决策时刻 最早入场 单笔计划风险元 单笔预留元 最长后续日",
    "blocks": "对象 序列 成本 区块天数 抽样次数 比较数 非正次数" + TAGS,
    "shared": G + " 成本 " + PERF + " 同时入选日数 涉及品种数 去最好年份元 去最好年份再去三笔元 " + A + TAGS + PASSED,
    "shared-trades": G
    + " 成本 品种 合约 方向 入场交易日 时间 出场交易日 平仓时间 原因 权益元 预算元 计划风险元 手续费元 滑点元 净额元",
    "shared-changes": "规则 排序 成本 共同交易 放弃笔数 放弃原净额元 新增笔数 其他七品种笔数 其他七品种净额元 后续新增三品种净额元 十减三净变化元",
    "independent": "规则 范围 成本 账户数 成交品种数 盈利品种数 成交笔数 净额合计元 去最佳品种净额元 去最好年份元 "
    + A
    + TAGS,
    "leave-market": "规则 成本 去掉品种 成交 净额元 相对十品种变化元 回撤元 亏损超限 盈利年数",
    "copper": "规则 成本 相对推迟交易分钟 " + PERF + " 超价带 新增 错过 变化净额元 " + A,
    "miss": "规则 成本 移除交易日 合约 原净额元 重算成交 重算净额元 所在年重算净额元 盈利年数 回撤元 亏损超限",
    "hog": "成本 分支 单独成交 单独净额元 切换成交 切换净额元 共同 放弃 放弃原净额元 新增 新增净额元 " + A,
    "pp": "规则 成本 信号 占仓 成交 占用日 隔夜数 笔均隔夜 合约数 到期笔数 毛额元 手续费及滑点元 净额元",
}


class Tables:
    def __init__(self, schema=SCHEMA):
        self.schema = schema
        self.buffers = {k: StringIO() for k in schema}
        self.writers = {k: csv.writer(v, lineterminator="\n") for k, v in self.buffers.items()}
        self.counts = Counter()
        for k, t in self.writers.items():
            t.writerow(schema[k].split())

    def put(self, key, *values):
        require(len(values) == len(self.schema[key].split()), "WIDTH_" + key)
        self.writers[key].writerow(values)
        self.counts[key] += 1

    def export(self, check):
        for k, t in self.buffers.items():
            publish(HERE / (k + ".csv"), t.getvalue().encode("utf-8-sig"), check)
        publish(HERE / "exports.json", self.counts, check)


def name(p, k):
    return MODE[k] if k in MODE else RULES[p][k][0]


def title(p, v):
    return (
        NAMES[p],
        p,
        v["key"] if v["tier"] is None else v["key"] + "-" + str(v["tier"]),
        name(p, v["key"]),
        percent(v["tier"]),
        v["tier"] or "",
    )


def bounds(t, row, what, key, group, case="基础"):
    for b in row["blocks"]:
        t.put("blocks", what, key, case, b["width"], b["draws"], group, b["below"], *money(b, "low corrected joint"))
    return [amount(weakest(row, a)) for a in ("low", "corrected", "joint")]


def annual(m):
    return [amount(m.get(str(y), 0)) for y in YEARS]


def flags(g):
    return [int(g[k]) for k in ("prior_economic", "strict_economic", "full")] + [
        "、".join(REASON[v] for v in g["failed"])
    ]


def inventory(t, rows, p, coverage):
    previous = ""
    dates = []
    months = set()
    later = set()
    ready = []
    for r in rows:
        d = r["day"]
        symbol = prior.lots(p, d)[0]
        far = market.next_month(p, symbol, d) if p == PP else ""
        if previous and previous != symbol:
            t.put("rolls", NAMES[p], d, previous, symbol, market.next_month(p, previous, d) if p == PP else "", far)
        previous = symbol
        if symbol:
            months.add(symbol)
            dates.append(d)
        if far:
            later.add(far)
        v = r["markets"][p]
        menu = unpack(p, v)
        why = REASONS.get(v, v) if menu is None else "可判断"
        state = ""
        if menu is not None:
            ready.append(d)
            if p == HOG:
                state = "趋势" if v["facts"]["strong"] else "反转"
            if p == CU and v["facts"]["breakout"]:
                state = "收缩突破" if v["facts"]["narrow"] else "普通突破"
            if p == PP:
                state = "周首" if v["facts"]["first"] else "周中"
        t.put("triggers", NAMES[p], p, d, symbol, far, why, state, " ".join(sorted(menu or {})))
        for k, e in sorted((menu or {}).items()):

            def clock(u):
                return f"{u // 60:02}:{u % 60:02}"

            t.put(
                "signals",
                NAMES[p],
                p,
                d,
                symbol,
                k,
                SIDES[e["side"]],
                clock(e["cut"]),
                clock(entry(e["cut"])),
                amount(e["risk"]),
                amount(e["reserve"]),
                e["age"],
            )
    c = coverage[p]
    require(len(dates) == c["main_days"] and len(ready) == c["ready"], "PERIOD_DAYS")
    t.put(
        "coverage",
        NAMES[p],
        p,
        dates[0],
        dates[-1],
        len(months),
        sum(1 for a, b in zip(dates, dates[1:]) if prior.lots(p, a)[0] != prior.lots(p, b)[0]),
        len(later),
        len(dates),
        c["main_5m"],
        c["main_bars"],
        c.get("main_empty_5m", 0),
        c.get("later_5m", 0),
        c.get("later_empty_5m", 0),
        len(ready),
        ready[0],
        ready[-1],
        c["decisions"],
    )


def product(t, p, x, rows, omissions):
    for tag in accounts(p):
        v = rows[tag]
        head = title(p, v)
        require(head[2] == tag, "TABLE_KEY")
        a, b = (v["metrics"][c] for c in BOTH)
        s = a["stages"]
        t.put(
            "summary",
            *head,
            a["signals"],
            a["held"],
            *[s.get(k, 0) for k in ("budget", "capital", "band", "empty")],
            *performance(a),
            *money(b, "net ex3"),
            amount(a["after_year"]),
            amount(b["after_year"]),
            amount(a["after_both"]),
            amount(b["after_both"]),
            amount(v["recent"]["base"]["net"]),
            *bounds(t, v, "账户", p + " " + tag, META["accounts"]),
            *flags(v["screen"]),
        )
        for c in CASES:
            m = v["metrics"][c]
            t.put("cases", *head, CASE[c], *performance(m), m["gaps"], m["exposed"], m["overnights"])
        for c in BOTH:
            m = v["metrics"][c]
            bill = replay(x, p, tag, c)
            require(all(m[k] == val for k, val in metrics(bill).items()), "EXPORT_BOOK")
            trades(t, head, c, bill)
            for y, amt in sorted(m["annual"].items()):
                t.put(
                    "annual",
                    *head,
                    COST[c],
                    y,
                    m["counts"][y],
                    amount(m["halves"][y + "H1"]),
                    amount(m["halves"][y + "H2"]),
                    amount(amt),
                )
            recent = v["recent"][c]
            t.put("recent", *head, COST[c], *performance(recent), *money(recent, "after_year after_both"))
            z = m["rolling"]
            t.put(
                "windows",
                NAMES[p],
                tag,
                COST[c],
                z["count"],
                z["positive"],
                amount(z["weakest"]),
                z["start"],
                z["end"],
                *money(z, "exq exyear"),
            )
            f = omissions[tag][c]
            t.put(
                "delivery",
                NAMES[p],
                tag,
                COST[c],
                f["year"],
                " ".join(f["contributions"]),
                amount(f["direct"]),
                f["count"],
                amount(f["retraded"]),
                f["breach"],
            )


def pair_table(t, p, items):
    effects = {"opposite": "反向", "retimed": "改时点", "repriced": "改出场或净额", "added": "新增", "lost": "放弃"}
    for tag, group in items.items():
        left, right = tag.split("_")
        for c, v in group.items():
            cnt = Counter(v["counts"])
            t.put(
                "pairs",
                NAMES[p],
                p,
                left,
                right,
                percent(TIERS[p]),
                COST[c],
                v["trades"],
                *money(v, "gross costs delta dd"),
                *[cnt[k] for k in ("same", *effects)],
                *money(v, "ex3 after_year"),
                *annual(v["annual"]),
                *bounds(t, v, "配对", p + " " + tag, PAIRED, COST[c]),
            )
            for day, kind, a, b in v["effects"]:
                t.put(
                    "effects", NAMES[p], left, right, COST[c], day, effects[kind], amount(a), amount(b), amount(b - a)
                )


def choices(t):
    for y in YEARS[2:]:
        a = read(SAVED / f"{y}.json.gz")
        for p, decisions in a["choices"].items():
            for key in MODES:
                d = decisions[key]
                pick = d["pick"]
                k = pick.split("-")[0] if pick else None
                t.put(
                    "choices",
                    NAMES[p],
                    p,
                    y,
                    MODE[key],
                    a["through"],
                    a["training_sessions"],
                    pick or "空仓",
                    name(p, k) if k else "",
                    len(d["rank"]) if key == "walk" else "",
                    d["inputs"][k]["count"] if k and key == "peers" else "",
                    " ".join(d["rank"]),
                )


def capacity(t, data):
    for k in COMMON:
        title = RULES[CU][k][0]
        for g in GROUP:
            for c, v in data["separate"][k][g].items():
                t.put(
                    "independent",
                    k,
                    GROUPS[g],
                    COST[c],
                    v["n"],
                    v["active"],
                    v["positive"],
                    v["count"],
                    *money(v, "net ex_product ex_year"),
                    *annual(v["annual"]),
                    *bounds(t, v, "独立账户相加", k + " " + g, 36, COST[c]),
                )
        for order in ORDERS:
            for g in GROUP:
                obj = data["pooled"][k][order][g]
                head = (k, title, ORDER[order], GROUPS[g])
                for c in BOTH:
                    m = obj["metrics"][c]
                    q = obj["detail"][c]
                    lower = bounds(t, obj, "共用账户", " ".join((k, order, g)), FAMILY) if c == "base" else [""] * 3
                    t.put(
                        "shared",
                        *head,
                        COST[c],
                        *performance(m),
                        q.get("collisions", 0),
                        len(q["executed"]),
                        *money(m, "after_year after_both"),
                        *annual(m["annual"]),
                        *lower,
                        *flags(obj["screen"]),
                    )
                    for i, j, p, s, side, before, cap, risk, start, end, why, net, fee, slip in q["positions"]:
                        t.put(
                            "shared-trades",
                            *head,
                            COST[c],
                            NAMES[p],
                            s,
                            SIDES[side],
                            DAYS[i],
                            stamp(start),
                            DAYS[j],
                            stamp(end),
                            EXIT[why],
                            *[amount(v) for v in (before, cap, risk, fee, slip, net)],
                        )
            for c, v in data["changes"][k][order].items():
                t.put(
                    "shared-changes",
                    k,
                    ORDER[order],
                    COST[c],
                    v["kept"],
                    v["lost"],
                    amount(v["displaced"]),
                    v["added"],
                    v["outside"],
                    *money(v, "extra subsequent_focus delta"),
                )


def diagnostics(t, detail):
    for k, group in detail["timing"].items():
        for c, what in group.items():
            for step in (0, 5, 10, 15):
                q = what["shifts"][str(step)]
                a = q["metrics"]
                v = q["changes"]
                n = Counter(v["counts"])
                t.put(
                    "copper",
                    k,
                    COST[c],
                    step,
                    *performance(a),
                    a["stages"].get("band", 0),
                    n["added"],
                    n["lost"],
                    amount(v["delta"]),
                    *annual(a["annual"]),
                )
            for a in what["miss"]:
                t.put(
                    "miss",
                    k,
                    COST[c],
                    a["day"],
                    a["month"],
                    amount(a["excluded"]),
                    a["count"],
                    *money(a, "net calendar"),
                    a["positive"],
                    amount(a["dd"]),
                    a["breach"],
                )
    for c in BOTH:
        for k, v in detail["regimes"]["branches"][c].items():
            t.put(
                "hog",
                COST[c],
                name(HOG, k),
                v["alone"],
                amount(v["solo_net"]),
                v["count"],
                amount(v["net"]),
                v["kept"],
                v["removed"],
                amount(v["removed_net"]),
                v["added"],
                amount(v["added_net"]),
                *annual(v["annual"]),
            )
        for k, v in detail["holding"][c].items():
            t.put(
                "pp",
                k,
                COST[c],
                *[v[j] for j in "eligible held trades active nights avg_nights months time_exits".split()],
                *money(v, "gross cost net"),
            )
        for key, bycost in detail["omission"].items():
            for p, r in bycost[c].items():
                t.put(
                    "leave-market",
                    key,
                    COST[c],
                    NAMES[p],
                    r["trades"],
                    *money(r, "net difference dd"),
                    r["breach"],
                    r["years"],
                )


def run(check=False):
    rows = history()
    results = read(RESULT)
    detail = read(CHECKS)
    t = Tables()
    coverage = read(HERE / "collection.json")["coverage"]
    choices(t)
    pace = src.Pacer()
    for p in PRODUCTS:
        inventory(t, rows, p, coverage)
        product(t, p, panel(rows, p), results["products"][p], detail["excluded"][p])
        pair_table(t, p, results["changes"][p])
        pace.pace()
    capacity(t, read(BREADTH))
    diagnostics(t, detail)
    expected = {
        "summary": META["accounts"],
        "pairs": PAIRED,
        "coverage": 10,
        "triggers": 14460,
        "rolls": 275,
        "copper": 56,
        "hog": 4,
        "shared": 72,
        "independent": 36,
        "choices": 80,
        "delivery": 226,
        "cases": len(CASES) * 113,
        "leave-market": 120,
    }
    require(all(t.counts[k] == v for k, v in expected.items()), "TABLE_SHAPES")
    t.export(check)
    print("tables", len(t.buffers), "rows", sum(t.counts.values()), "positions", t.counts["trades"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
