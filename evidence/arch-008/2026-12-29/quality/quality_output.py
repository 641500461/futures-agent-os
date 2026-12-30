"""Local desktop evidence, with reproducible account, opportunity and contract drill-downs."""

from __future__ import annotations
import argparse
from collections import defaultdict
from functools import lru_cache
import json

from quality_rules import (
    HERE,
    START,
    STARTS,
    FIRST,
    BOTH,
    PRODUCTS,
    CORE,
    TIERS,
    NAMES,
    POLICIES as GROUPS,
    REGISTRY as SPECS,
    ADDITIONS,
    DAYS,
    REFERENCE,
    PRIMARY,
    CASES,
    build,
    publish,
    read,
    require,
    src,
    ss,
)
from quality_book import operate, settle
import quality_follow as extra_checks
import quality_challenge as challenge
import quality_eval as primary
import quality_reference as independent
import quality_contrast as contrast
import quality_windows as rolling
import quality_stress as stresses
import quality_access as access
import quality_timing as timing

from size_output import (
    ticket,
    by_product,
    money,
    FIELDS,
    WHY as REJECTED,
    LABEL as COSTS,
    REASONS,
    FAILURES,
    DESCRIPTIONS,
    serial,
    overview,
)
from quality_contrast import bounds
from protect_labels import content

PREFERRED = PRIMARY
FOCUS = extra_checks.WATCH
LABEL = {**COSTS, "supp_delay": "无补充信号（应与加压相同）"}
WHY = {**REJECTED, "sleeve": "第二仓超过 0.15%", "condition": "第二仓条件不符"}
ROLES = {"core": "核心波段"}
MODES = {
    "one": "固定一手",
    "small": "目标 0.10%",
    "normal": "目标 0.15%",
    "wide": "目标 0.25%",
    "duo": "至多两手",
    "cost": "低费用占比",
    "trend": "日周同向",
    "calm": "回撤限制",
    "earned": "组合已实现利润",
    "local": "品种已实现利润",
}
DETAIL = {
    "one": "每笔固定一手。",
    "small": "加手后每笔目标风险不超过 0.10%。",
    "normal": "加手后每笔目标风险不超过 0.15%。",
    "wide": "加手后每笔目标风险不超过 0.25%，聚丙烯仍为 0.15%。",
    "duo": "加手后每笔目标风险不超过 0.15%，最多两手。",
    "cost": "仅当费用及滑点不超过单手风险的 10%，且档案中的跳空估算值不超过止损距离时，允许加至 0.15%。",
    "trend": "仅当已完成的周线信号与二十日方向均同向时，允许加至 0.15%。",
    "calm": "仅当前日末回撤低于计提资金的 0.50% 时，允许加至 0.15%。",
    "earned": "只在组合截至前日已平仓净利足以覆盖所有新增手数计划风险时，允许加至 0.15%。",
    "local": "只在本品种截至前日已平仓净利足以覆盖本笔新增手数计划风险时，允许加至 0.15%。",
}
SHORT = {
    "solo": "去聚丙烯单仓",
    "incoming": "仅聚丙烯后入",
    "release": "仅聚丙烯先入",
    "shared": "聚丙烯双向共持",
    "old5": "原五品种单仓",
    "old4": "去铜单仓",
    "base": "最多五仓",
    "single": "五品种单仓",
    "four": "去铜单仓",
    "pp": "仅聚丙烯可加手",
    "cu": "仅沪铜可加手",
    "lh": "仅生猪可加手",
    "cf": "仅棉花可加手",
    "y": "仅豆油可加手",
    "light": "聚丙烯、棉花、豆油可加手",
    "all": "第二仓不限方向",
    "opposite": "第二仓反向",
    "prior": "前日已有仓再反向",
    "ppOnly": "第二仓仅聚丙烯",
    "lightOnly": "第二仓限聚丙烯、棉花、豆油",
    "counter": "第二仓限三品种且反向",
    "spare": "第二仓风险限 0.15%",
}


def identify(n):
    g, m, p = SPECS[n]
    return (SHORT[g] if p == "pool" else NAMES[p]) + " · " + MODES[m]


def definition(n):
    g, m, p = SPECS[n]
    rule = GROUPS[g]
    limit = rule["slots"]
    if p != "pool":
        intro = NAMES[p] + "独立资金账户。"
    elif n in ADDITIONS:
        intro = {
            "solo": "剔除聚丙烯，四品种共享一仓。",
            "incoming": "只允许聚丙烯作为第二个品种进入。",
            "release": "已安排聚丙烯时才允许其他品种进入第二仓。",
            "shared": "允许一份聚丙烯持仓与一个其他品种共持，任一方都可先入。",
        }[g] + ("仅聚丙烯可以加手。" if m != "one" else "")
    elif limit == 2:
        intro = SHORT[g] + ("。" if g == "all" else "，第二仓计划风险不得超过 0.15%。")
        if g == "counter":
            intro += "可作第二仓的品种为聚丙烯、棉花和豆油。"
    elif g == "base":
        intro = "每个品种最多一仓，允许跨品种同持。"
    else:
        intro = ("剔除沪铜。" if g in ("old4", "four") else "") + "全账户只持一个品种。"
        if g in ("pp", "cu", "lh", "cf", "y", "light"):
            intro += SHORT[g] + "。"
    limit_text = "加手时加倍计提新增冲击，单笔资金预留限 10%，最多五手。单手仍按原硬上限审查。" if m != "one" else ""
    return intro + DETAIL[m] + limit_text


def spec(n, y, c):
    return {"范围": NAMES.get(SPECS[n][2], "组合"), "账户": n, "策略": identify(n), "起点": y, "成本": LABEL[c]}


def source_data():
    results = read(primary.RESULT)["accounts"]
    funds = read(primary.CASH)
    pairs = read(primary.PAIR)
    require(set(results) == set(SPECS) - set(ADDITIONS), "REGISTRY")
    stable = {**read(challenge.OUTPUT), **read(extra_checks.OUTPUT)}
    mixed = read(challenge.MIXED)
    extra = read(independent.REF)["results"]
    for dest, path in ((mixed, extra_checks.MIXED), (extra, extra_checks.FUNDING)):
        for y, rows in read(path).items():
            dest[y].update(rows)
    added = read(access.OUT)
    summaries = comparisons()
    for n in ADDITIONS:
        result = results[n] = added["accounts"][n]
        q = added["changes"].get(REFERENCE + ">" + n)
        if q:
            summaries["tests"][n] = dict(
                joint=q["metrics"],
                deletion=q["tail"],
                confidence=q["interval"],
                economic=result["gate"]["cost_and_tail"],
                level=result["gate"]["full"],
                complete=result["gate"]["full"] and q["metrics"] and q["tail"] and q["interval"],
            )
        for y in map(str, STARTS):
            funds[y]["daily"][n] = added["daily"][y][n]
    for k, r in added["changes"].items():
        summaries["comparisons"][k] = r
        a, b = k.split(">")
        for y in map(str, STARTS):
            pairs[y][k] = {"from": a, "to": b, **{c: r["periods"][y + "_" + c] for c in BOTH}}
    for y, rows in read(access.CALENDARS).items():
        for n in ADDITIONS:
            mixed[y][n] = rows[n]
    require(set(SPECS) == set(results), "ENLARGED")
    return results, funds, pairs, stable, mixed, extra


@lru_cache(maxsize=1)
def comparisons():
    return read(contrast.OUT)


@lru_cache(maxsize=1)
def restarts():
    return read(rolling.OUT)


@lru_cache(maxsize=1)
def shocks():
    return read(stresses.OUT)


@lru_cache(maxsize=1)
def access_windows():
    return read(access.WINDOWS)


def describe_mixed(items, ref):
    rows = items["paths"]
    pairs = list(zip(rows, ref["paths"], strict=True))
    details = {k: v for k, v in items.items() if k != "paths"}
    details.update(
        diff=challenge.describe([a[0] - b[0] for a, b in pairs]),
        worse_dd=sum(a[2] > b[2] for a, b in pairs),
        both=sum(a[0] > b[0] and a[2] <= b[2] for a, b in pairs),
        tied=sum(a[0] == b[0] for a, b in pairs),
        worst_cohort=max(v[-1] for v in rows),
    )
    return details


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
    products = {p: by_product(book.orders, p) for p in PRODUCTS if SPECS[n][2] in ("pool", p)}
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
                mixed=describe_mixed(mixed[y][n], mixed[y][REFERENCE]),
            )
        if c == "stress" and n in shocks():
            out["shocks"] = shocks()[n]["results"][y]
        start = FIRST[year]
        a = restarts()[n][c]["paths"][start:]
        b = restarts()[REFERENCE][c]["paths"][start:]
        worst = min(a, key=lambda e: e[2])
        out["daily"] = {
            **rolling.matched(b, a),
            "cash": challenge.describe([r[2] for r in a]),
            "start": DAYS[worst[0]],
            "end": DAYS[worst[0] + rolling.SIZE - 1],
        }
    if n in ADDITIONS and c == "stress":
        out["mixed"] = describe_mixed(mixed[y][n], mixed[y][REFERENCE])
        lo = FIRST[year]
        out["shocks"] = {
            k: stresses.summaries(values, access_windows()[REFERENCE][k], lo, k)
            for k, values in access_windows()[n].items()
        }
    if n in ADDITIONS:
        out["risk_profile"] = contrast.distribution(book)
    else:
        out["risk_profile"] = comparisons()["profiles"][y + "_" + c][n]
    out["peak"] = logged["journey"]["peak"]
    out["bottom"] = logged["journey"]["bottom"]
    out["by_year"] = {k: sum(t.quantity for t in book.orders if DAYS[t.signal.i].startswith(k)) for k in z["annual"]}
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
    if (n not in FOCUS and n not in ADDITIONS) or label["成本"] != LABEL["stress"]:
        return
    for p, (net, count, dd, lots, removed) in t.get("without", {}).items():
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
            "单次漏单最差总净利元": money(t.get("omit", {}).get("minimum")),
            "随机日历数": mixed["net"]["n"],
            "盈利次数": mixed["net"]["positive"],
            "随机最小净利元": money(mixed["net"]["minimum"]),
            "随机第五百分位元": money(mixed["net"]["p05"]),
            "随机中位净利元": money(mixed["net"]["median"]),
            "随机中位笔数": mixed["counts"]["median"],
            "随机回撤95分位元": money(mixed["dd"]["p95"]),
            "比原单仓净利高": mixed["diff"]["positive"],
            "比原单仓回撤大": mixed["worse_dd"],
            "净利高且回撤不大": mixed["both"],
            "净利差额第五百分位元": money(mixed["diff"]["p05"]),
            "单品种亏损超限日历数": mixed["counts_tail"]["breach_paths"],
            "同持亏损超限日历数": mixed["counts_tail"]["joint_paths"],
            "每21日抽查252日空仓窗口数": window.get("n"),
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
            if SPECS[b][2] != market:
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
                detail = comparisons()["comparisons"][key]
                bundle[key][year + "_" + c] = dict(
                    info=detail["periods"][year + "_" + c],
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


def detail_ticket(x, t, c):
    """Post-run illustration only. Hold the attempt and its quantity fixed when varying the next tradable open."""
    row = ticket(t)
    s = t.signal
    z = x.terms[s.key]
    row["facts"] = [z.distance, z.friction, z.gap, z.week, z.move20]
    row["delays"] = []
    cases = ("plus5_base", "plus10_base", "delay") if c == "base" else ("plus5_stress", "plus10_stress", "combined")
    for future in cases:
        ref = settle(x, s, future, t.quantity)
        if isinstance(ref, str):
            row["delays"].append(ref)
        else:
            leg, price = ref
            row["delays"].append([leg.start, leg.end, leg.reason, price.net])
    return row


def rules_for(p):
    return {CORE[p]: [NAMES[p] + "核心", DESCRIPTIONS[CORE[p]]]}


def panel(x, p, raw, pace, tables):
    accounts, info, pairs, stable, mix, extra = raw
    seat_map = {}
    tickets = []
    views = {}
    tags = [n for n, z in SPECS.items() if z[2] == p]
    for n in tags:
        g, m, _ = SPECS[n]
        gate = accounts[n]["gate"]
        failed = [FAILURES[a] for a in gate["failed"]]
        v = views[n] = dict(
            name=identify(n),
            definition=definition(n),
            joint=comparisons()["tests"].get(n),
            slots=GROUPS[g]["slots"],
            mode=m,
            group=g,
            secondary=n in ADDITIONS,
            follow=n in extra_checks.EXTRA_NAMES,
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
                "追加细查": int(n in extra_checks.EXTRA_NAMES),
                "事后共持实验": int(n in ADDITIONS),
                "四组方向匹配": int(v["joint"]["joint"]) if v["joint"] else "",
                "差额删减通过": int(v["joint"]["deletion"]) if v["joint"] else "",
                "差额校正通过": int(v["joint"]["confidence"]) if v["joint"] else "",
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
                realized_by_product = defaultdict(int)
                last = {}
                for t in book.orders:
                    product = t.signal.p
                    require(last.get(product, -1) < t.begin, "PRIOR_CLOSE")
                    last[product] = t.end
                    k = (t.signal.key, t.quantity, c)
                    if k not in seat_map:
                        seat_map[k] = len(tickets)
                        tickets.append(detail_ticket(x, t, c))
                    i = seat_map[k]
                    require(tickets[i]["net"] == t.priced.net, "DUPLICATE")
                    entries.append([i, t.before, t.cap, t.target, realized_by_product[product]])
                    realized_by_product[product] += t.priced.net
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
        reference=REFERENCE if p == "pool" else p + ".one",
        shocks=stresses.LABELS,
        prior=comparisons()["former"] if p == "pool" else {},
        timing={
            n: {k: {f: j for f, j in v.items() if f != "masks"} for k, v in z.items()}
            for n, z in read(timing.OUT).items()
        }
        if p == "pool"
        else {},
        contract_source="TqSdk dated monthly contract archives; main 5m, 15m, hour, daily, closed week features, 2021-01-04 to 2026-12-21",
        featured=PREFERRED if p == "pool" else p + ".normal",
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
            small = read(independent.WALK)
            body["walk"] = {k: v for k, v in small.items() if k != "training"}
        dest = out / ("overview-result.json" if p == "pool" else "products/" + p + "-result.json")
        publish(dest, (serial(body) + "\n").encode(), check)
        print(p, len(body["accounts"]), len(body["tickets"]), flush=True)
    for name, rows in tables.items():
        publish(out / (name + ".csv"), content(rows), check)
    print("Tables", {k: len(v) for k, v in tables.items()}, flush=True)


def show(check=False, out=HERE):
    shell = (HERE / "quality.html.in").read_text()
    javascript = (HERE / "quality.js.in").read_text()
    for p in ("pool", *PRODUCTS):
        name = "overview-result.json" if p == "pool" else "products/" + p + "-result.json"
        data = json.loads((out / name).read_bytes())
        for tab in ("compare", "report") if p == "pool" else ("report",):
            if tab == "compare":
                display = "加手与增加交易的效果"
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
    from pathlib import Path

    cli.add_argument("--out", type=Path, default=HERE)
    args = cli.parse_args()
    if args.part != "pages":
        save_tables(args.check, args.out)
    if args.part != "data":
        show(args.check, args.out)
