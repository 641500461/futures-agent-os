"""Reconcile cash in integer fen and export local review tables. All CSV amounts are CNY."""

from __future__ import annotations
from collections import Counter
import argparse
import csv
from io import StringIO
from statistics import median

from market_scope import HERE, PRODUCTS, NAMES, LAST, SWING, grid, costs, prior, read, publish, require
from specialized_rules import studies
from cashbook import operate, CASES
from specialized_eval import archive_series, TARGET
from swing_statistics import TRADE_CASES
from subbar_compare import DEST as FIVE, revised
from entry_diagnostics import DEST as MORE
from swing_book import stamp

NAMES_CASE = {
    "base": "基础",
    "double": "双倍滑点",
    "stress": "费用及滑点加压",
    "delay": "延迟一根",
    "combined": "延迟并加压",
    "shorter": "持有期缩短",
    "longer": "持有期延长",
    "reverse": "方向反转",
    "thin": "薄量盈利归零",
    "flat": "当日离场",
}
MODE = {"budget": "按预算", "one": "独立一手"}
KINDS = {"single": "方向", "curve": "跨期", "pair": "跨品种"}
EXITS = {
    "stop": "止损或跟踪保护",
    "target": "止盈",
    "spread": "价差止损",
    "time": "到期",
    "roll": "换月",
    "cut": "年度或样本截止",
    "flat": "当日退出",
}
FAIL = {
    "sample": "不足30笔",
    "years": "正收益不足五年",
    "ending": "2025或2026未盈利",
    "without_three": "剔除最佳三笔后未盈利",
    "direction": "未胜反向",
    "funded": "保证金不足",
    "budget": "发生超限",
    "frequency": "交易分布不足",
    "halves": "盈利半年不足七个",
    "periods": "分期未全为正",
    "stress_test": "近两年加压未盈利",
    "concentration": "过度依赖单年",
    "blocks": "区块下界未过",
    "family": "140项校正未过",
    "simultaneous": "500项校正未过",
    "incomplete": "缺可靠退出价格",
    **{k: NAMES_CASE[k] + "未盈利" for k in TRADE_CASES},
}
STAGES = ("budget", "capital", "band", "empty", "trades", "unresolved")
TITLES = ("预算拦截", "资金不足", "价格偏离", "开盘无量", "实际模拟笔数", "未能核价")
PROFILE = {
    "DCE.pp": "聚丙烯检验箱沿回摆、燃油先行、增仓突破和隔夜回踩。燃油是对照品种，未引入外部成本数据。",
    "CZCE.CF": "棉花将春夏和秋季拆开，并比较单腿棉花与棉花、聚丙烯各一手的相对走势。季节是假设，未用产量数据。",
    "DCE.c": "玉米分别检验秋冬缺口、周区间收复、低波突破及豆粕相对强弱。跨期取主力之后的下一个奇数月。",
    "SHFE.fu": "燃料油将夜盘延续与日盘放量回吐分开，另看与聚丙烯的相对变化。没有引入外盘油价。",
    "SHFE.au": "黄金夜盘较长，单独观察凌晨最后一小时、早市重开缺口与金铜分化。重点检查一手风险和双腿滑点。",
    "SHFE.cu": "沪铜区分凌晨延续、近远月偏离和铜铁共振。跨期按逐月相邻合约计算，每腿各收费用。",
    "DCE.lh": "生猪没有夜盘，缺口相对昨日收盘定义。另检验六十日动量回撤与玉米相对变化。一手合约乘数影响预算。",
    "DCE.i": "铁矿石按一手波动和更高费用压力检验增仓突破、减仓回补和铜铁分化。无港口库存或现货数据。",
    "DCE.m": "豆粕比较春夏增仓、夜盘冲击回吐、玉米共振和粕油轮动。粕油组合为两手独立计费。",
    "DCE.y": "豆油检验下半年回撤、夜盘缺口、燃油联动与粕油趋势。按交易日期切换历史最小变动价位。",
}


def money(n):
    if n is None:
        return ""
    return f"{n / 100:.2f}"


def pct(n, d):
    return round(n * 100 / d, 2) if d else None


def save_table(name, columns, rows, check=False):
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        require(len(row) == len(columns), "CSV_WIDTH")
        writer.writerow(row)
    publish(HERE / name, stream.getvalue().encode("utf-8-sig"), check)


def summary_label(record):
    a = record["metrics"]["base"]
    test = record["test"]
    if "incomplete" in test["failed"]:
        return "路径不全"
    if not a["trades"]:
        return "无成交"
    if test["strong"]:
        return "历史门槛通过"
    if test["pre"]:
        return "统计证据不足"
    return "未过稳定性条件" if a["net"] > 0 else "基础未盈利"


def lowest(values, tag):
    return min((v[tag] for v in values), default=None)


def market(data, p, details):
    source = [r[2] for r in read(SWING / "tapes" / (p + ".json.gz")) if r[2]]
    obs = prior.dates()[1][p]
    binds = [s for s, n in obs.values()]
    sig = {s.key: s for s in studies(p)}
    risks = {k: [] for k in KINDS}
    for row in data:
        for k, r in row["events"].get(p, {}).items():
            if k in sig and r:
                risks[sig[k].kind].append(r["risk"])
    # Tally reasons for rejection when the corresponding policy was flat.
    tally = Counter()
    for v in details["rules"].values():
        t = v["account"]
        tally.update({k: t["stages"].get(k, 0) for k in STAGES})
        tally.update({k: t[k] for k in ("signals", "while_held", "actionable")})
    require(sum(tally[k] for k in STAGES) == tally["actionable"], "FLAT_COUNT")
    return dict(
        name=NAMES[p],
        first=next(iter(obs)),
        front=len(set(binds)),
        rolls=sum(u != v for u, v in zip(binds, binds[1:])),
        effective=len(source),
        tick=grid(p, LAST) * costs(p)[0].mult,
        mult=costs(p)[0].mult,
        rate=costs(p)[1],
        shock=costs(p)[2],
        trend=pct(sum(abs(v["eff"]) >= 0.4 for v in source), len(source)),
        range_share=pct(sum(abs(v["eff"]) < 0.32 for v in source), len(source)),
        medians={k: round(median(v)) if v else None for k, v in risks.items()},
        signals=tally,
        profile=PROFILE[p],
    )


def log_entry(p, k, tag, t, days):
    leg, r = t.leg, t.priced
    gross = sum(sum(v) for v in leg.marks)
    fee = r.fee_in + r.fee_out
    slip = r.slip_in + r.slip_out
    require(gross - fee - slip - r.penalty == r.net == sum(r.pnl), "TRADE_MISMATCH")
    return [
        NAMES[p],
        p,
        tag,
        k,
        days[t.begin],
        stamp(leg.start),
        days[t.end],
        stamp(leg.end),
        t.months[0],
        "多" if t.side == 1 else "空",
        t.months[1] if len(t.months) == 2 else "",
        ("空" if t.side == 1 else "多") if len(t.months) == 2 else "",
        t.end - t.begin,
        *map(money, (t.before, t.cap, t.risk, t.reserve, leg.margin, gross, fee, slip, r.penalty, r.net)),
        int(-r.net > t.cap),
        leg.gap,
        leg.thin,
        EXITS[leg.reason],
    ]


def legs(t):
    rows = []
    for j, (start, end, _, _, slip_in, slip_out, _) in enumerate(t.leg.costs):
        gross = sum(day[j] for day in t.leg.marks)
        rows.append([gross, start, end, slip_in, slip_out])
    require(sum(r[0] - sum(r[1:]) for r in rows) == t.priced.net, "COST_PER_LEG")
    return rows


def paired_review(t, other, fine, p, k):
    same_day = other.get(t.begin)
    if not same_day:
        case = fine[t.begin]["events"][p][k]["paths"]["base"]
        return case if isinstance(case, str) else "account"
    require(
        same_day.months == t.months and same_day.side == t.side and same_day.leg.start == t.leg.start, "PAIRED_CLOCK"
    )
    return [stamp(same_day.leg.end), EXITS[same_day.leg.reason], same_day.priced.net]


def payload(data, report, more, five, check):
    from specialized_eval import yearly

    require(set(NAMES_CASE) == set(CASES), "LABELS")
    fine = revised(data, read(HERE / "subbar-edits.json.gz"))
    days = prior.dates()[0]
    marketrows = []
    totals = []
    scenarios = []
    yearly_rows = []
    opportunities = []
    rolls = []
    ledger = []
    walk_rows = []
    diagnostics = []
    fine_rows = []
    detail = {}
    for p in PRODUCTS:
        first = market(data, p, more[p])
        obs = prior.dates()[1][p]
        prev = ""
        for d, (symbol, _) in obs.items():
            if symbol != prev:
                rolls.append([NAMES[p], p, d, prev, symbol, "换月" if prev else "首月"])
                prev = symbol
        c = report["coverage"][p]
        v = five["coverage"][p]
        marketrows.append(
            [
                NAMES[p],
                p,
                first["first"],
                LAST,
                c["main_days"],
                c["later_days"],
                c["main_bars"],
                c["later_bars"],
                v["main5"],
                v["later5"],
                c["ready"],
                c["curve_ready"],
                first["front"],
                first["rolls"],
                first["mult"],
                money(first["tick"]),
                first["trend"],
                first["range_share"],
                *map(money, first["medians"].values()),
            ]
        )
        detail[p] = dict(first, coverage=c, five=v, display=more[p]["display"], rules={}, walk=report["walk"][p])
        bookyear = yearly(data, p)
        require(bookyear == report["walk"][p], "YEAR_REPLAY")
        selected = bookyear["policy"]
        for yr, q in bookyear["training"].items():
            require(q == read(HERE / "selection" / f"{yr}.json")[p], "TRAIN_TEST")
            walk_rows.append(
                [
                    NAMES[p],
                    p,
                    yr,
                    q["latest"],
                    selected[yr] or "空仓",
                    bookyear["metrics"]["base"]["counts"][yr],
                    *[money(bookyear["metrics"][key]["annual"][yr]) for key in ("base", "stress", "combined")],
                ]
            )
        for study in studies(p):
            k = study.key
            ru = detail[p]["rules"][k] = dict(
                title=study.title,
                kind=study.kind,
                days=study.days,
                peer=study.peer,
                memo=study.memo,
                opportunity=more[p]["rules"][k],
            )
            z = ru["opportunity"]
            h = z["account"]
            retries = z["retry"]["base"]
            opportunities.append(
                [
                    NAMES[p],
                    p,
                    study.title,
                    k,
                    h["signals"],
                    h["while_held"],
                    h["actionable"],
                    *[h["stages"].get(t, 0) for t in STAGES],
                    retries["retried"],
                    retries["displaced"],
                    retries["trades"],
                    money(retries["net"]),
                    money(z["retry"]["stress"]["net"]),
                    money(z["five_retry"]["base"]["net"]),
                    money(z["five_retry"]["stress"]["net"]),
                ]
            )
            diagnostics.append(
                [
                    NAMES[p],
                    p,
                    k,
                    h["matched"],
                    h["overnight"],
                    h["unresolved"],
                    money(h["hold"]),
                    money(h["day"]),
                    money(h["diff"]),
                    h["benefit"],
                    *[
                        v
                        for group in ("align", "against", "mixed", "missing")
                        for v in (h["micro"][group].get("trades", 0), money(h["micro"][group].get("net", 0)))
                    ],
                ]
            )
            for scope in prior.SCOPES:
                record = report["fixed"][p][scope][k]
                metrics = record["metrics"]
                smaller = five["comparison"][p][scope][k]
                baseline = operate(data, p, k, scope)
                a = baseline.metric
                require(a == metrics["base"], "RECONCILE_BASE")
                for t in baseline.orders:
                    ledger.append(log_entry(p, k, MODE[scope], t, days))
                ru[scope] = dict(measures=record, smaller=smaller, grade=summary_label(record))
                if scope == "budget":
                    actual = operate(fine, p, k, scope)
                    require(actual.metric["net"] == smaller["base"]["net"], "FINE_ACCOUNT")
                    other = {t.begin: t for t in actual.orders}
                    ru["ledger"] = [
                        [
                            t.begin,
                            stamp(t.leg.start)[11:],
                            stamp(t.leg.end),
                            t.side,
                            list(t.months),
                            t.risk,
                            t.cap,
                            t.priced.fee_in + t.priced.fee_out,
                            t.priced.slip_in + t.priced.slip_out,
                            EXITS[t.leg.reason],
                            t.priced.pnl,
                            t.leg.gap,
                            legs(t),
                            paired_review(t, other, fine, p, k),
                        ]
                        for t in baseline.orders
                    ]
                tags = [NAMES[p], p, MODE[scope], study.title, k]
                for case, m in metrics.items():
                    scenarios.append(
                        tags
                        + [
                            NAMES_CASE[case],
                            m["trades"],
                            money(m["gross"]),
                            money(m["fee"]),
                            money(m["slip"]),
                            money(m["penalty"]),
                            money(m["net"]),
                            money(m["dd"]),
                            m["breach"],
                            int(m["incomplete"]),
                        ]
                    )
                for case, m in smaller.items():
                    fine_rows.append(
                        tags
                        + [
                            NAMES_CASE[case],
                            metrics[case]["trades"],
                            m["new_fills"],
                            m["original_only"],
                            m["fine_only"],
                            m["changed_net"],
                            money(metrics[case]["net"]),
                            money(m["net"]),
                            money(m["difference"]),
                            m["breach"],
                            int(m["incomplete"]),
                        ]
                    )
                for y, profit in a["annual"].items():
                    yearly_rows.append(
                        tags
                        + [
                            y,
                            a["counts"][y],
                            money(profit),
                            money(metrics["stress"]["annual"][y]),
                            money(metrics["combined"]["annual"][y]),
                        ]
                    )
                totals.append(
                    tags
                    + [
                        KINDS[study.kind],
                        study.days,
                        a["trades"],
                        a["legs"],
                        a["overnight_trades"],
                        a["winrate"],
                        a["factor"],
                        *[money(a[t]) for t in ("gross", "fee", "slip", "net")],
                        a["pct"],
                        money(a["dd"]),
                        a["dd_pct"],
                        money(a["worst"]),
                        a["breach"],
                        a["over_cap"],
                        a["margin_call"],
                        money(a["peak_margin"]),
                        sum(y > 0 for y in a["annual"].values()),
                        money(a["ex3"]),
                        *[money(metrics[t]["net"]) for t in CASES[1:]],
                        money(smaller["base"]["net"]),
                        *[money(lowest(record["bounds"], field)) for field in ("low", "corrected", "joint")],
                        summary_label(record),
                        "、".join(FAIL[v] for v in record["test"]["failed"]),
                    ]
                )
    require(
        len(totals) == 140 and len(fine_rows) == 700 and len(scenarios) == 1400 and len(yearly_rows) == 840, "ROW_COUNT"
    )
    export_tables(
        dict(
            marketrows=marketrows,
            rolls=rolls,
            totals=totals,
            scenarios=scenarios,
            yearly_rows=yearly_rows,
            opportunities=opportunities,
            diagnostics=diagnostics,
            ledger=ledger,
            walk_rows=walk_rows,
            fine_rows=fine_rows,
        ),
        check,
    )
    return detail


def export_tables(v, check):
    tags = ["品种", "代码", "资金", "规则", "规则标识"]

    def save(filename, key, fields):
        save_table(filename + ".csv", fields, v[key], check)

    save(
        "coverage",
        "marketrows",
        "品种 代码 开始 截止 主力天数 远月天数 主力15分 远月15分 主力5分 远月5分 可决策日 月差可决策日 主力合约数 换月次数 乘数 最新每跳元 方向效率至少四成占比% 效率低于32%占比% 单腿风险中位元 跨期风险中位元 跨品种风险中位元".split(),
    )
    save("rolls", "rolls", "品种 代码 日期 旧合约 新合约 事件".split())
    save(
        "summary",
        "totals",
        tags
        + "类别 持有上限 笔数 合约往返 跨日笔数 胜率% 盈利因子 毛额元 手续费元 滑点元 净额元 收益率% 日末最大回撤元 最大回撤% 最差单笔元 亏损超限次数 超预算入场次数 保证金异常 峰值保证金元 盈利年数 去最佳三笔元".split()
        + [NAMES_CASE[k] + "元" for k in CASES[1:]]
        + "五分钟复核元 未校正下界元 校正140项元 校正500项元 结论 未通过条件".split(),
    )
    save(
        "scenarios",
        "scenarios",
        tags + "情景 笔数 毛额元 手续费元 滑点元 额外扣减元 净额元 日末最大回撤元 超限次数 未完成".split(),
    )
    save(
        "five",
        "fine_rows",
        tags
        + "情景 原笔数 复核笔数 仅原执行 仅5分钟 同入场日盈亏不同 原净额元 5分钟净额元 差异元 超限次数 未完成".split(),
    )
    save("yearly", "yearly_rows", tags + "年度 笔数 净额元 加压元 延迟并加压元".split())
    save(
        "opportunities",
        "opportunities",
        "品种 代码 规则 标识 信号数 持仓时信号 空仓时信号".split()
        + list(TITLES)
        + "重试成交笔数 原成交被挤出笔数 重试后总笔数 重试后总净额元 重试并加压元 重试后5分钟元 重试并加压5分钟元".split(),
    )
    save(
        "attribution",
        "diagnostics",
        "品种 代码 规则标识 配对笔数 其中跨日 同日无法核价 原持仓元 相同入场当日平仓元 持有差额元 持有更优笔数 末1及5分同向笔数 同向元 反向笔数 反向元 其他笔数 其他元 缺失笔数 缺失元".split(),
    )
    save(
        "trades",
        "ledger",
        "品种 代码 资金 规则标识 进场交易日 开始时间 出场交易日 结束时间 主合约 方向 另一合约 另一方向 持仓跨日数 之前权益元 单笔预算元 事前风险元 预留资金元 峰值保证金元 毛额元 手续费元 滑点元 额外扣减元 净额元 超限 跳空或价差穿透 薄量 离场原因".split(),
    )
    save(
        "annual-choice",
        "walk_rows",
        "品种 代码 年份 最后训练日 入选规则 交易笔数 当年净额元 当年加压元 当年延迟并加压元".split(),
    )


def year_coverage(check=False):
    windows = read(HERE / "collection.json")["windows"]
    fine = read(HERE / "subbar-collection.json")["batches"]
    days, bindings = prior.dates()
    for spans in (windows, fine):
        dates = []
        for batch in spans:
            require(batch["first"][:4] == batch["last"][:4], "OVERLAP_YEAR")
            dates.extend(d for d in days if batch["first"] <= d <= batch["last"])
        require(dates == list(days), "CALENDAR_SPAN")
    rows = []
    for p in PRODUCTS:
        prev = ""
        for year in map(str, prior.YEARS):
            source = [d for d in days if d.startswith(year) and d in bindings[p]]
            counts = Counter()
            for spans, tag in ((windows, "coverage"), (fine, "counts")):
                for part in spans:
                    if part["first"].startswith(year):
                        counts.update(part[tag][p])
            rolls = 0
            for d in source:
                current = bindings[p][d][0]
                rolls += bool(prev and current != prev)
                prev = current
            require(
                counts["main_days"] == len(source)
                and counts["main_bars"] == sum(bindings[p][d][1] // 15 for d in source),
                "YEAR_DAYS",
            )
            require(
                counts["main_bars"] * 3 == counts["main5"] and counts["later_bars"] * 3 == counts["later5"],
                "YEAR_SUBBARS",
            )
            require(
                counts["main_days"]
                == sum(counts[t] for t in ("ready", "warm", "roll", "end", "missing_daily", "thin_prior", "thin_am")),
                "DAY_FILTER",
            )
            rows.append(
                [
                    NAMES[p],
                    p,
                    year,
                    source[0],
                    source[-1],
                    len(source),
                    counts["later_days"],
                    len(source) - counts["later_days"],
                    rolls,
                    *[
                        counts[t]
                        for t in (
                            "warm",
                            "roll",
                            "end",
                            "missing_daily",
                            "thin_prior",
                            "thin_am",
                            "ready",
                            "curve_ready",
                            "main_bars",
                            "later_bars",
                            "main5",
                            "later5",
                        )
                    ],
                ]
            )
    save_table(
        "coverage-by-year.csv",
        "品种 代码 年度 首交易日 末交易日 主力天数 后月天数 后月缺口 实际换月次数 预热天数 预热后换月过滤 年度或末日过滤 日线不足 前日成交不足 当日成交不足 日盘可判断日 跨期可判断日 主力15分 后月15分 主力5分 后月5分".split(),
        rows,
        check,
    )


def compile_tables(check=False):
    year_coverage(check)
    data, _ = archive_series()
    report = read(TARGET)
    results = payload(data, report, read(MORE), read(FIVE), check)
    for p in PRODUCTS:
        publish(HERE / "products" / (p + "-result.json"), dict(code=p, mode="pure_script", data=results[p]), check)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    compile_tables(parser.parse_args().check)
