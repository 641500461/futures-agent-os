"""Produce compact, offline, re-computable Chinese desktop reports and detailed tables."""

from __future__ import annotations
import argparse
from collections import defaultdict
from decimal import Decimal
from functools import lru_cache
import json
from statistics import median
from size_rules import (
    HERE,
    START,
    STARTS,
    FIRST,
    BOTH,
    PLAN,
    PRODUCTS,
    CORE,
    TIERS,
    NAMES,
    GROUPS,
    ALL,
    SPECS,
    SECOND,
    DAYS,
    REFERENCE,
    CASES,
    build,
    publish,
    read,
    require,
    src,
    ss,
)
from size_book import operate
import size_guard as guard
import size_challenge as challenge
import size_eval as primary
import size_reference as independent
from protect_labels import FAIL, FLOW, CASES as COSTS, EXITED, content, overview
from session_rules import DESIGNS

PREFERRED = "end.dynamic"
FOCUS = (*challenge.WATCH, *guard.WATCH)
MODES = {
    "one": "固定一手",
    "reserve": "按预留资金",
    "risk": "风险等额",
    "dynamic": "按剩余风险",
    "two": "二等分留量",
    "three": "三等分留量",
}
DETAIL = {
    "one": "每笔最多一手。",
    "reserve": "每笔以可计提资金的 10% 为预留资金目标，按合约和开仓费用折算。受单品种及共同风险限额约束。",
    "risk": "每笔以可计提资金的 0.10% 为风险目标。软目标不足一手时，仅在硬上限容许时取一手。",
    "dynamic": "核心按剩余风险、已有仓位分配，目标至多 0.25%。补充信号单笔目标 0.05%，合计上限 0.15%。软目标可取整到一手。",
    "two": "核心按风险池的一半和 10% 预留资金取较小手数。多手目标加倍计提额外冲击，补充信号最多一手，合计上限 0.15%。",
    "three": "核心按风险池的三分之一和 10% 预留资金取较小手数。多手目标加倍计提额外冲击，补充信号最多一手，合计上限 0.15%。",
}
LABEL = {
    **COSTS,
    "delay": "晚一档",
    "shorter": "缩短持有或提前离场",
    "longer": "延长持有或推迟离场",
    "quarter": "核心改用 15 分钟撮合",
    "plus5_base": "核心晚 5 分钟",
    "plus5_stress": "核心晚 5 分钟并加压",
    "plus10_base": "核心晚 10 分钟",
    "plus10_stress": "核心晚 10 分钟并加压",
    "impact": "多手额外冲击翻倍",
    "partial": "只成交第一手",
    "supp_delay": "仅补充信号延迟并加压",
}
WHY = {**FLOW, "sleeve": "补充信号预算不足", "held": "已有持仓或仓位占用"}
FAILURES = {**FAIL, **{k: LABEL[k] + "未通过" for k in ("partial", "impact", "supp_delay")}}
REASONS = {**EXITED, "flat": "日内平仓"}
ROLES = {"core": "核心波段", "day": "日内", "swing": "补充波段"}
DESCRIPTIONS = {
    "AV": "首小时跌破后回抽做空，主力较后月升水且近五日走强时跳过。固定止损，2R 止盈。",
    "CA": "收缩突破，止损按实际成交价平移。14:30 浮盈不足 1R 时，自 14:45 起离场。",
    "HS": "周初日线和已完成周线向下，饲料相对动量确认后做空，日末调整止损。",
    "FL": "周初相对动量或收缩突破，冲突时放弃。日末毛盈利达到 1R 后，下一交易日止损至少移到入场价。",
    "YT": "周线同向后只做波动收缩突破，止盈固定 2R。",
}
SHORT = {
    "old4": "四品种单仓",
    "old5": "五品种单仓",
    "base": "五品种核心",
    "open": "加早盘日内",
    "noon": "加午后日内",
    "day": "加早午日内",
    "fade": "加回归日内",
    "flow": "加增仓日内",
    "swing": "加早午短波段",
    "rotate": "日内与短波段切换",
    "end": "加尾盘波段",
    "pair": "加午后日内及尾盘",
    "dual": "加增仓日内及尾盘",
    "intra": "仅早午日内",
    "short": "仅早午短波段",
    "flow_only": "仅增仓日内",
    "nocu": "铜只做增仓日内",
    "cash4": "四品种核心",
    "nolh": "去生猪加增仓日内",
    "balanced": "仅三品种补日内",
}
FIELDS = (
    "first last n signals trades lots multi winrate wins factor fee slip extra_slip net gross pct dd dd_pct trough "
    "annual counts ex3 after_both after_year margin_days peak_margin_bound peak_risk peak_slots peak_reserve "
    "worst worst_cohort over_cap cohort_over breach exceeded_plan concurrent_dates overnight_trades rolling "
    "ex2026 flow core day swing gaps ties best"
).split()


def money(v):
    return f"{Decimal(str(v)) / 100:.2f}" if v is not None else ""


def mid(rows):
    return median(rows) if rows else 0


def identify(n):
    g, m, p = ALL[n]
    title = SHORT[g] if p == "pool" else ("核心波段" if g == "base" else SHORT[g])
    return title + " · " + MODES[m]


def spec(n, y, c):
    return {
        "范围": NAMES.get(ALL[n][2], "组合"),
        "账户": n,
        "策略": identify(n),
        "研究": "首轮" if n in SPECS else "追加",
        "起点": y,
        "成本": LABEL[c],
    }


def bounds(v):
    return [min((a[k] for a in v), default=None) for k in ("low", "corrected", "joint")]


def source_data():
    results = read(primary.RESULT)["accounts"]
    funds = read(primary.CASH)
    pairs = read(primary.PAIR)
    more = read(guard.OUTPUT)
    results.update(more["accounts"])
    for y in map(str, STARTS):
        funds[y]["daily"].update(more["daily"][y])
        pairs[y].update(more["pairs"][y])
    require(set(ALL) == set(results), "REGISTRY")
    stable = {**read(challenge.OUTPUT), **read(guard.WINDOW)}
    mixed = {**read(challenge.MIXED)}
    for y, items in read(guard.MIXED).items():
        mixed[y].update(items)
    extra = read(independent.REF)["results"]
    return results, funds, pairs, stable, mixed, extra


def by_product(trades, p):
    t = [v for v in trades if v.signal.p == p]
    costs = sum(a.priced.slip_in + a.priced.slip_out + a.priced.fee_in + a.priced.fee_out for a in t)
    return dict(
        n=len(t),
        lots=sum(a.quantity for a in t),
        cash=sum(a.priced.net for a in t),
        dist=[sum(a.quantity == i for a in t) for i in range(1, 6)],
        cost=costs,
        day=sum(a.priced.net for a in t if a.role == "day"),
        swing=sum(a.priced.net for a in t if a.role == "swing"),
        core=sum(a.priced.net for a in t if a.role == "core"),
        unit_margin=mid([a.leg.margin // a.quantity for a in t]),
        unit_risk=mid([a.signal.risk for a in t]),
        risk=mid([a.risk for a in t]),
        margin=mid([a.leg.margin for a in t]),
        reserve=mid([a.reserve for a in t]),
        unit_reserve=mid([a.signal.reserve for a in t]),
        high=max((a.quantity for a in t), default=0),
    )


def ticket(t):
    s = t.signal
    leg = t.leg
    z = t.priced
    trace = []
    if t.role == "core":
        for lo, low, hi, high, last in leg.trace:
            trace.append([lo, low * t.quantity, hi, high * t.quantity, last])
    require(not trace or (len(trace) == len(leg.marks) and trace[-1][-1] == leg.end), "TRACE")
    return dict(
        i=s.i,
        p=s.p,
        k=s.k,
        role=s.role,
        contract=s.month,
        cut=s.cut,
        side=s.side,
        start=leg.start,
        end=leg.end,
        risk=s.risk,
        reserve=s.reserve,
        tick=s.tick,
        margin=leg.margin,
        used=t.risk,
        funded=t.reserve,
        n=t.quantity,
        cost=list(z[:4]),
        marks=z.pnl,
        net=z.net,
        gross=sum(v[0] for v in leg.marks),
        why=leg.reason,
        gap=leg.gap,
        tie=leg.tie,
        thin=leg.thin,
        trace=trace,
    )


@lru_cache(maxsize=1)
def exposures():
    return read(HERE / "exposure.json.gz")


def row_info(n, year, c, accounts, data, stable, mixed, extra, book):
    v = accounts[n]
    y = str(year)
    m = v["metrics" if year == 2021 else "recent"]
    lim = bounds(v["bounds" if year == 2021 else "recent_bounds"][c])
    z = m[c]
    logged = data[y]["daily"][n][c]
    require(
        logged["net"] == book.net and book.cash - START == z["net"] and len(book.orders) == z["trades"], "REPORT_LEDGER"
    )
    products = {p: by_product(book.orders, p) for p in PRODUCTS if ALL[n][2] in ("pool", p)}
    require(
        sum(t["n"] for t in products.values()) == z["trades"] and sum(t["cash"] for t in products.values()) == z["net"],
        "ATTRIBUTION",
    )
    out = {k: z[k] for k in FIELDS}
    out.update(
        start=FIRST[year],
        products=products,
        bounds=lim,
        monthly=logged["journey"]["months"],
        cases={
            k: [m[k][q] for q in ("net", "trades", "lots", "dd", "breach", "cohort_over", "margin_days")] for k in CASES
        },
    )
    if n in stable:
        s = stable[n]
        if year == 2021:
            out["window"] = {k: obj["fresh"] for k, obj in s[c]["windows"].items()}
            out["years"] = {k: a[0] for k, a in s[c]["year"].items()}
        if c == "stress":
            out.update(
                without=s[y]["absent"],
                omit=s[y]["influence"],
                mixed={k: d for k, d in mixed[y][n].items() if k != "paths"},
            )
    if c == "stress" and n in exposures()[y]:
        out["exposure"] = exposures()[y][n]
    if n in extra[y]:
        out["funding"] = extra[y][n][c]
    return out


def collect_tables(tables, label, period, n, book, journal):
    t = period
    base = {
        **label,
        "总笔数": t["trades"],
        "总手数": t["lots"],
        "多手笔数": t["multi"],
        "年均笔数": round(t["trades"] / len(t["annual"]), 3),
        "毛利元": money(t["gross"]),
        "手续费元": money(t["fee"]),
        "滑点含冲击元": money(t["slip"]),
        "其中额外冲击元": money(t["extra_slip"]),
        "净利元": money(t["net"]),
        "收益率百分比": t["pct"],
        "回撤元": money(t["dd"]),
        "回撤百分比": t["dd_pct"],
        "胜率百分比": t["winrate"],
        "盈利因子": t["factor"],
        "分配超预算": t["over_cap"],
        "实际亏损超计划笔数": t["exceeded_plan"],
        "实际亏损超品种上限笔数": t["breach"],
        "批次超限": t["cohort_over"],
        "最多同持品种": t["peak_slots"],
        "最高合计计划风险元": money(t["peak_risk"]),
        "合计最高保证金上界元": money(t["peak_margin_bound"]),
        "核心波段净元": money(t["core"]["net"]),
        "补充波段净元": money(t["swing"]["net"]),
        "日内净元": money(t["day"]["net"]),
        "去最佳年再去三笔元": money(t["after_both"]),
        "单项下界元": money(t["bounds"][0]),
        "校正下界元": money(t["bounds"][1]),
        "宽族下界元": money(t["bounds"][2]),
    }
    tables["summary"].append(base)
    for p, u in t["products"].items():
        tables["allocation"].append(
            {
                **label,
                "品种": NAMES[p],
                "成交笔数": u["n"],
                "总手数": u["lots"],
                **{f"{i}手成交笔数": q for i, q in enumerate(u["dist"], 1)},
                "单手峰值保证金中位元": money(u["unit_margin"]),
                "单手信号预留中位元": money(u["unit_reserve"]),
                "单手计划风险中位元": money(u["unit_risk"]),
                "每笔峰值保证金中位元": money(u["margin"]),
                "每笔信号预留中位元": money(u["reserve"]),
                "每笔计划风险中位元": money(u["risk"]),
                "手续费与滑点元": money(u["cost"]),
                "核心波段净元": money(u["core"]),
                "补充波段净元": money(u["swing"]),
                "日内净元": money(u["day"]),
                "净利元": money(u["cash"]),
            }
        )
    for y, total in t["annual"].items():
        trades = [a for a in book.orders if DAYS[a.signal.i].startswith(y)]
        require(len(trades) == t["counts"][y] and sum(a.priced.net for a in trades) == total, "ANNUAL_MARKS")
        tables["annual"].append(
            {
                **label,
                "年": y,
                "成交笔数": len(trades),
                "总手数": sum(a.quantity for a in trades),
                "多手笔数": sum(a.quantity > 1 for a in trades),
                "盈利笔数": sum(a.priced.net > 0 for a in trades),
                "净利元": money(total),
                **{NAMES[p] + "笔数": sum(a.signal.p == p for a in trades) for p in PRODUCTS},
                **{ROLES[k] + "笔数": sum(a.role == k for a in trades) for k in ROLES},
                **{ROLES[k] + "净元": money(sum(a.priced.net for a in trades if a.role == k)) for k in ROLES},
            }
        )
    for case, (net, count, lots, dd, breach, cohort, margin) in t["cases"].items():
        if label["成本"] == LABEL["stress"]:
            tables["scenarios"].append(
                {
                    **label,
                    "成本": LABEL[case],
                    "标识": case,
                    "净利元": money(net),
                    "笔数": count,
                    "手数": lots,
                    "回撤元": money(dd),
                    "实际超品种上限": breach,
                    "合计超限批次": cohort,
                    "资金不足日数": margin,
                }
            )
    if n not in FOCUS or label["成本"] != LABEL["stress"]:
        return
    for p, (net, count, dd, lots, removed) in t["without"].items():
        tables["without"].append(
            {
                **label,
                "移除": NAMES[p],
                "被移除品种原净元": money(removed),
                "原净利元": money(t["net"]),
                "移除后重新分配净利元": money(net),
                "原减移除后元": money(t["net"] - net),
                "移除后笔数": count,
                "移除后手数": lots,
                "移除后回撤元": money(dd),
            }
        )
    mixed = t["mixed"]
    window = t.get("window", {}).get("252", {})
    tables["stability"].append(
        {
            **label,
            "净利元": money(t["net"]),
            "单次漏单最差总净利元": money(t["omit"]["minimum"]),
            "随机日历数": mixed["net"]["n"],
            "盈利次数": mixed["net"]["positive"],
            "随机最小净利元": money(mixed["net"]["minimum"]),
            "随机第五百分位元": money(mixed["net"]["p05"]),
            "随机中位净利元": money(mixed["net"]["median"]),
            "随机中位笔数": mixed["counts"]["median"],
            "随机回撤95分位元": money(mixed["dd"]["p95"]),
            "252日空仓窗口数": window.get("n"),
            "空仓盈利窗数": window.get("positive"),
            "最差窗口元": money(window.get("minimum")),
        }
    )
    if "funding" in t:
        for style, z in t["funding"].items():
            tables["funding"].append(
                {
                    **label,
                    "变化": style,
                    "净利元": money(z["net"]),
                    "笔数": z["trades"],
                    "手数": z["lots"],
                    "固定成交每边加一跳净元": money(z["plus_tick"]),
                    "计比例费用进位净利下界元": money(z["rounded_floor"]),
                    "回撤元": money(z["dd"]),
                    "最大合计保证金上界元": money(z["peak_margin_bound"]),
                    "资金不足日数": z["margin_days"],
                }
            )
    if label["起点"] != 2021:
        return
    trades = {a.signal.key: a for a in book.orders}
    for signal, cash, cap, target, q, got, risk, reserve, code in journal:
        a = trades.get(signal.key)
        require(bool(got) == (a is not None), "AUDIT_ATTEMPT")
        tables["orders"].append(
            {
                "账户": n,
                "交易日": DAYS[signal.i],
                "决策": ss.stamp(ss.minute(DAYS[signal.i], signal.cut))[11:],
                "品种": NAMES[signal.p],
                "合约": signal.month,
                "规则": signal.k,
                "来源": ROLES[signal.role],
                "方向": "多" if signal.side > 0 else "空",
                "前日权益元": money(cash),
                "品种上限元": money(cap),
                "单手计划风险元": money(signal.risk),
                "单手预留元": money(signal.reserve),
                "目标手数": target,
                "获准手数": q,
                "成交手数": got,
                "风险元": money(risk),
                "预留元": money(reserve),
                "结果": WHY[code],
                "入场": ss.stamp(a.leg.start) if a else "",
                "出场": ss.stamp(a.leg.end) if a else "",
                "退出原因": REASONS[a.leg.reason] if a else "",
                "峰值保证金元": money(a.leg.margin) if a else "",
                "手续费元": money(sum(a.priced[:2])) if a else "",
                "滑点元": money(sum(a.priced[2:4])) if a else "",
                "净利元": money(a.priced.net) if a else "",
            }
        )


def compact_pairs(pairs, tables, market):
    bundle = defaultdict(dict)
    for year, series in pairs.items():
        for key, z in series.items():
            a, b = z["from"], z["to"]
            if ALL[b][2] != market:
                continue
            for c in BOTH:
                m = z[c]
                add = m["change"]
                sign = bounds(m["bounds"])
                tables["pairs"].append(
                    {
                        "范围": NAMES.get(market, "组合"),
                        "起点": year,
                        "成本": LABEL[c],
                        "对照": a,
                        "试验": b,
                        "差额元": money(m["delta"]),
                        "增加笔数": m["trades"],
                        "新增净元": money(add["extra"]),
                        "原有失去净元": money(add["lost"]),
                        "共同成交变化元": money(add["repriced"]),
                        "额外费用元": money(m["costs"]),
                        "去最佳年元": money(m["after_year"]),
                        "去三大入场日元": money(m["ex3"]),
                        "单项下界元": money(sign[0]),
                        "校正下界元": money(sign[1]),
                        "宽族下界元": money(sign[2]),
                    }
                )
                bundle[key][year + "_" + c] = dict(
                    net=m["delta"],
                    trades=m["trades"],
                    cost=m["costs"],
                    dd=m["dd"],
                    annual=m["annual"],
                    ex3=m["ex3"],
                    exyear=m["after_year"],
                    change=add,
                    bounds=sign,
                )
    return bundle


def rules_for(p):
    items = {CORE[p]: [NAMES[p] + "核心", DESCRIPTIONS[CORE[p]]]}
    for k in PLAN["sleeves"]:
        slot = 2 if k == "E" else int(k in ("P", "J", "G", "MP", "RP", "SP"))
        idx = int(p in ("DCE.pp", "CZCE.CF", "DCE.y")) if k == "E" else int(k not in ("F", "G"))
        items[k] = DESIGNS[p][slot * 2 + idx]
    return items


def serial(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")


def panel(x, p, raw, pace, tables):
    accounts, info, pairs, stable, mix, extra = raw
    seat_map = {}
    tickets = []
    views = {}
    tags = [n for n, z in ALL.items() if z[2] == p]
    for n in tags:
        g, m, _ = ALL[n]
        gate = accounts[n]["gate"]
        failed = [FAILURES[a] for a in gate["failed"]]
        v = views[n] = dict(
            name=identify(n),
            definition=(GROUPS[g]["label"] if p == "pool" else NAMES[p] + identify(n).split(" · ")[0])
            + "。"
            + DETAIL[m],
            core=GROUPS[g]["core"],
            channels=GROUPS[g]["channels"],
            slots=GROUPS[g]["slots"],
            mode=m,
            group=g,
            secondary=n in SECOND,
            pass_cost=gate["cost_and_tail"],
            pass_all=gate["full"],
            failed=failed,
            periods={},
        )
        tables["screen"].append(
            {
                "范围": NAMES.get(p, "组合"),
                "账户": n,
                "说明": v["name"],
                "研究": "首轮" if n in SPECS else "追加",
                "成本执行及尾部通过": int(v["pass_cost"]),
                "完整通过": int(v["pass_all"]),
                "未过项目": "、".join(failed),
            }
        )
        for year in STARTS:
            for c in BOTH:
                journal = []
                book = operate(x, n, c, year, journal=journal)
                row = row_info(n, year, c, accounts, info, stable, mix, extra, book)
                entries = []
                for t in book.orders:
                    k = (t.signal.key, t.quantity, c)
                    if k not in seat_map:
                        seat_map[k] = len(tickets)
                        tickets.append(ticket(t))
                    i = seat_map[k]
                    require(tickets[i]["net"] == t.priced.net, "DUPLICATE")
                    entries.append([i, t.before, t.cap, t.target])
                row["fills"] = entries
                row["rejects"] = [
                    [s.i, s.p, s.k, s.cut, s.side, q0, q, s.risk, cap, s.reserve, code, s.role, s.month]
                    for s, cash, cap, q0, q, got, _, _, code in journal
                    if not got
                ]
                require(len(entries) + len(row["rejects"]) == row["signals"], "CANDIDATES")
                collect_tables(tables, spec(n, year, c), row, n, book, journal)
                v["periods"][str(year) + "_" + c] = row
        pace.pace()
    markets = overview()
    active = list(PRODUCTS) if p == "pool" else [p]
    return dict(
        mode="pure_script",
        authority="research_only",
        promotion=False,
        schedule_change=False,
        first=DAYS[0],
        last=DAYS[-1],
        days=DAYS,
        funds=START,
        units="integer fen unless indicated",
        market=p,
        products={
            a: dict(**markets[a], risk=TIERS[a], name=NAMES[a], rules=rules_for(a), code=CORE[a]) for a in active
        },
        modes=MODES,
        why=WHY,
        reasons=REASONS,
        roles=ROLES,
        labels=LABEL,
        reference=REFERENCE,
        featured=PREFERRED if p == "pool" else p + ".base.dynamic",
        accounts=views,
        tickets=tickets,
        pairs=compact_pairs(pairs, tables, p),
    )


def save_tables(check=False, out=HERE):
    paneldata = source_data()
    tables = defaultdict(list)
    pace = src.Pacer()
    x = build()
    for p in ("pool", *PRODUCTS):
        body = panel(x, p, paneldata, pace, tables)
        if p == "pool":
            small = read(independent.WALK)["result"]
            for series in small.values():
                for cost in (*BOTH, "combined"):
                    del series[cost]["journal"], series[cost]["daily"]
            body["walk"] = small
        dest = out / ("overview-result.json" if p == "pool" else "products/" + p + "-result.json")
        publish(dest, (serial(body) + "\n").encode(), check)
        print(p, len(body["accounts"]), len(body["tickets"]), flush=True)
    for name, rows in tables.items():
        publish(out / (name + ".csv"), content(rows), check)
    print("Tables", {k: len(v) for k, v in tables.items()}, flush=True)


def show(check=False, out=HERE):
    shell = (HERE / "size.html.in").read_text()
    javascript = (HERE / "size.js.in").read_text()
    for p in ("pool", *PRODUCTS):
        name = "overview-result.json" if p == "pool" else "products/" + p + "-result.json"
        data = json.loads((out / name).read_bytes())
        for tab in ("compare", "report") if p == "pool" else ("report",):
            if tab == "compare":
                display = "风险预算与成交频率"
                copy = {**data, "tickets": []}
                copy["accounts"] = {
                    n: {
                        **v,
                        "periods": {
                            k: {f: a for f, a in z.items() if f not in ("fills", "rejects")}
                            for k, z in v["periods"].items()
                        },
                    }
                    for n, v in data["accounts"].items()
                }
                dest = out / "compare.html"
            else:
                display = NAMES.get(p, "五品种组合") + "逐笔复核"
                dest = out / ("report.html" if p == "pool" else "products/" + p + "-report.html")
                copy = data
            page = (
                shell.replace("@@TITLE@@", display)
                .replace("@@TAB@@", tab)
                .replace("@@SCRIPT@@", javascript)
                .replace("@@DATA@@", serial(copy))
            )
            require("@@" not in page, "TEMPLATE")
            publish(dest, page.encode(), check)
            print(dest.name, len(page), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    cli.add_argument("--part", choices=["data", "pages", "both"], default="both")
    args = cli.parse_args()
    if args.part != "pages":
        save_tables(args.check)
    if args.part != "data":
        show(args.check)
