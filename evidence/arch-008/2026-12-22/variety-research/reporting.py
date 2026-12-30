"""Build portable, Chinese-language results from derived cash paths. Never contacts the provider."""

from __future__ import annotations

import argparse
import csv
from io import StringIO
import json

from pack import read_package, unpack, evaluate
from control import veto
from replay import by_period
from reconcile import recalc, limits, stability
from screening import read, report_path, metrics
from signals import BOOK
from sources import HERE, PRODUCTS, SPLITS, require

NAMES = {
    "DCE.lh": "生猪",
    "DCE.i": "铁矿石",
    "CZCE.CF": "棉花",
    "DCE.c": "玉米",
    "DCE.m": "豆粕",
    "DCE.pp": "聚丙烯",
    "DCE.y": "豆油",
    "SHFE.au": "黄金",
    "SHFE.cu": "沪铜",
    "SHFE.fu": "燃料油",
}
TITLES = {"fit": "开发期", "check": "筛选期", "test": "留出期", "seen": "近期观察"}
FAMILIES = {"intraday": "日内", "overnight": "隔夜", "swing": "跨日"}
PERIODS = {
    "A": "09:15 → 11:25",
    "AD": "09:15 → 14:55",
    "B": "10:00 → 14:55",
    "P": "13:45 → 14:55",
    "N": "21:15 → 22:55",
    "ND": "21:15 → 日盘 14:55",
    "ON": "14:45 → 下一交易日早盘",
    "SW": "14:45 → 下一交易日尾盘，同向可续持",
}
SCENARIOS = {
    "base": "主情景",
    "project": "项目原费率",
    "double": "每边两跳",
    "stress": "成本加压",
    "later": "延迟五分钟",
    "combined": "联合加压",
}
ISSUES = {
    "development": "开发或筛选未过",
    "coverage": "数据覆盖",
    "complete": "路径完整性",
    "sample": "交易笔数",
    "net": "净额不为正",
    "all_halves": "半年有亏损或持平",
    "quarters": "盈利季度不足四个",
    "double": "两跳滑点",
    "delayed": "延迟入场",
    "stress": "成本加压",
    "combined": "联合加压",
    "best_days": "依赖最佳三天",
    "largest_trade": "依赖最大盈利单",
    "thin": "薄量敏感",
    "opposite": "未胜过反向对照",
    "simultaneous_lower": "重采样下界未过零",
}
COST_LABELS = {
    "base": "每边 1 跳，平今至少按平昨费计算，等待 3 分钟",
    "project": "每边 1 跳，项目原始费率，保留平今优惠，等待 3 分钟",
    "double": "每边 2 跳，主情景费率，等待 3 分钟",
    "stress": "每边 2 跳，主情景手续费两倍，铁矿石四倍，等待 3 分钟",
    "later": "每边 1 跳，主情景费率，等待 5 分钟",
    "combined": "每边 2 跳，主情景手续费两倍，铁矿石四倍，等待 5 分钟",
}
FIELDS = (
    "valid",
    "trades",
    "signals",
    "intervals",
    "gross",
    "fees",
    "slip",
    "net",
    "drawdown",
    "win",
    "long",
    "stops",
    "gaps",
    "best",
    "worst",
    "worst_intratrade",
    "long_net",
    "short_net",
    "trimmed",
    "thin_adjusted",
    "half",
    "quarter",
    "half_trades",
    "positive",
    "negative",
)


def money(v, places=2, sign=False):
    if v is None:
        return "中断"
    return format(v / 100, ("+" if sign and v > 0 else "") + ",." + str(places) + "f")


def positive(v):
    return v is not None and v > 0


def reason(a):
    if not a["valid"]:
        return "退出路径中断"
    if not a["trades"]:
        return "无成交样本"
    if a["gross"] <= 0:
        return "未扣费已无盈利"
    if a["gross"] <= a["fees"]:
        return "无法覆盖手续费"
    if a["net"] <= 0:
        return "再扣滑点后无盈利"
    if any(v <= 0 for v in a["half"].values()):
        return "净额为正，分期不稳"
    return "各半年净额为正"


def table(header, rows):
    def line(r):
        return "|" + "|".join(str(x).replace("|", "∣") for x in r) + "|"

    return "\n".join([line(header), line(["---"] * len(header)), *(line(r) for r in rows)])


def series(p, receipt, code, details):
    data = unpack(p, receipt)
    _, vals = evaluate(p, data, code, controls=True)
    dates = tuple(data[0])
    require(all(v.metrics == details[k] for k, v in vals.items()), "REPORT_DISAGREEMENT")
    options = {}
    for k in SCENARIOS:
        value = vals[k]
        m = value.metrics
        display = {key: m[key] for key in FIELDS}
        valid = m["valid"]
        deals = []
        if valid:
            for x in value.deals:
                deals.append(
                    [
                        x["start"],
                        x["end"],
                        x["symbol"],
                        x["side"],
                        x["gross"],
                        x["fees"],
                        x["slip"],
                        x["net"],
                        x["stopped"],
                        x["gap"],
                        x["thin"],
                        x["worst"],
                    ]
                )
        options[k] = dict(
            m=display,
            daily=value.daily if valid else [],
            deals=deals,
            months=by_period(dates, value.daily, 1) if valid else {},
        )
    independent, path = recalc(p, receipt, receipt["signals"].index(code), "base")
    require(
        (independent is None and not vals["base"].metrics["valid"])
        or (
            independent is not None
            and path["cash"] == vals["base"].daily
            and all(vals["base"].metrics[k] == v for k, v in independent.items())
        ),
        "CASH_MISMATCH",
    )
    return dict(
        options=options,
        controls={k: vals[k].metrics["net"] for k in ("long", "short", "opposite")},
        dates=dates,
        stability=stability(independent, path, limits()) if independent is not None else None,
        budget=veto(p, data, code) if independent is not None else None,
    )


def build():
    history = {s: read(report_path(s))["items"] for s in SPLITS}
    stocks = {s: metrics(s) for s in SPLITS}
    raw = {s: read_package(s) for s in ("test", "seen")}
    instruments = []
    calendars = {}
    for p in PRODUCTS:
        train, select, test, seen = (history[s][p] for s in SPLITS)
        code = select["choice"]
        rule = BOOK[code]
        require(test["choice"] == seen["choice"] == code, "CHOICE_DRIFT")
        groups = {}
        for stage in ("test", "seen"):
            series_data = series(p, raw[stage]["receipts"][p], code, stocks[stage][p][code])
            dates = series_data.pop("dates")
            require(calendars.setdefault(stage, dates) == dates, "REPORT_DATES")
            groups[stage] = series_data
        shortlist = []
        for group, info in train["leaders"].items():
            c = info["code"]
            shortlist.append(
                dict(
                    name=BOOK[c].title,
                    code=c,
                    group=FAMILIES[group],
                    fit=stocks["fit"][p][c]["base"]["net"],
                    check=stocks["check"][p][c]["base"]["net"],
                    train_ok=info["pass_screen"] and train["source_ok"],
                    check_ok=select["screen"][c]["pass_screen"] and select["source_ok"],
                )
            )
        chosen = stocks["test"][p][code]["base"]
        instruments.append(
            dict(
                product=p,
                label=NAMES[p],
                slug=p.split(".")[1].upper(),
                policy=rule.title,
                code=code,
                horizon=rule.horizon,
                group=FAMILIES[rule.group],
                time=PERIODS[rule.horizon],
                idea=(
                    "昨收位于最近二十日高低区间的顶部或底部两成，近五日方向一致，尾盘未明显转向。"
                    if code == "channel"
                    else rule.rationale
                ),
                train_n=train["compared"],
                train_ok=train["qualified"],
                qualified=select["qualified"],
                shortlist=shortlist,
                pass_test=test["passed"],
                failed=test["failed"],
                evidence=test["bounds"],
                status=reason(chosen),
                seen_ok=seen["passed"],
                recent_failed=seen["failed"],
                walk=train["walk"],
                fit=stocks["fit"][p][code]["base"]["net"],
                check=stocks["check"][p][code]["base"]["net"],
                test=groups["test"],
                seen=groups["seen"],
            )
        )

    def rank(row):
        a = row["test"]["options"]["base"]["m"]
        return (
            row["pass_test"],
            row["qualified"],
            positive(a["net"]),
            sum(v > 0 for v in a["half"].values()),
            a["net"] or 0,
        )

    instruments.sort(key=rank, reverse=True)
    return (
        dict(instruments=instruments, calendar=calendars, scenario=SCENARIOS, hints=COST_LABELS, flags=ISSUES),
        history,
        stocks,
    )


def csv_text(header, rows):
    out = StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return "\ufeff" + out.getvalue()


def cash(v):
    return "" if v is None else f"{v / 100:.2f}"


def comparisons(stocks, history):
    for p in PRODUCTS:
        chosen = history["check"][p]["choice"]
        for stage in SPLITS:
            for code, vals in stocks[stage][p].items():
                c = BOOK[code]
                for option in SCENARIOS:
                    item = vals[option]
                    row = [
                        NAMES[p],
                        p,
                        TITLES[stage],
                        c.title,
                        c.code,
                        FAMILIES[c.group],
                        int(code == chosen),
                        SCENARIOS[option],
                        item["days"],
                        int(item["valid"]),
                        item["trades"],
                        item["win"],
                    ]
                    yield row + [
                        cash(item[k]) if item["valid"] else ""
                        for k in ("gross", "fees", "slip", "net", "drawdown", "worst", "best")
                    ]


def trades(data):
    for r in data["instruments"]:
        for stage in ("test", "seen"):
            for k in SCENARIOS:
                for start, end, symbol, side, gross, fee, slip, net, stopped, gap, thin, worst in r[stage]["options"][
                    k
                ]["deals"]:
                    yield [
                        r["label"],
                        r["code"],
                        TITLES[stage],
                        SCENARIOS[k],
                        symbol,
                        start,
                        end,
                        "多" if side == 1 else "空",
                        *map(cash, [gross, fee, slip, net, worst]),
                        int(stopped),
                        int(gap),
                        int(thin),
                    ]


def overview(data):
    rows = data["instruments"]
    return {
        k: sum(test(r) for r in rows)
        for k, test in dict(
            fit=lambda r: r["qualified"],
            positive=lambda r: positive(r["test"]["options"]["base"]["m"]["net"]),
            stable=lambda r: (
                r["test"]["options"]["base"]["m"]["valid"]
                and min(r["test"]["options"]["base"]["m"]["half"].values()) > 0
            ),
            stress=lambda r: positive(r["test"]["options"]["stress"]["m"]["net"]),
            combined=lambda r: positive(r["test"]["options"]["combined"]["m"]["net"]),
            passed=lambda r: r["pass_test"],
            recent=lambda r: r["pass_test"] and r["seen_ok"],
        ).items()
    }


def markdown(data, hist, stocks):
    rows = data["instruments"]
    stats = overview(data)

    def m(r, k="base", stage="test"):
        return r[stage]["options"][k]["m"]

    def moneylist(vs):
        return [money(i) for i in vs]

    def judgement(r):
        if r["pass_test"]:
            return "留出通过" if r["seen_ok"] else "留出通过，近期存疑"
        return "复核未过" if r["qualified"] else "仅诊断"

    def low(r):
        return min((v["low"] for v in r["evidence"]), default=None)

    blocks = [
        "# 十个期货品种的多周期净收益回测",
        f"**{stats['passed']}/10 通过留出期全部条件，{stats['recent']}/10 同时通过近期观察。** 先在开发期逐品种对比 330 个组合，在 2024 年从每品种三个候选中选定一条。{stats['fit']} 条通过前两阶段。没有通过的品种仍保留一个诊断对象，后续盈利不能改变其资格。",
        f"留出期为 2025 年 1 月至 2026 年 6 月，共 {len(data['calendar']['test'])} 个交易日。以一手计算，{stats['positive']} 个主情景净额为正，{stats['stable']} 个连续三个半年为正，{stats['stress']} 个在成本加压下为正，{stats['combined']} 个在联合加压下为正。这些数均含诊断对象。每个品种单独测算，没有合并为账户收益。",
        "[解读](findings.md) · [按品种查看成本、曲线与交易](report.html) · [逐年与预算复核](audit.md) · [信号与开仓](opportunities.md) · [日期移位对照](timing.md) · [筛选与成本口径](METHOD.md) · [全部候选](comparisons.csv) · [留出期与近期逐笔](trades.csv) · [复算与限制](README.md)",
        "## 一手人民币净额",
        "主情景等待 3 分钟，每边 1 跳，平今至少按平昨收费。成本加压为每边 2 跳，手续费两倍，铁矿石四倍。联合加压再将等待延长到 5 分钟。金额包含开平费用和滑点，回撤列为按日累计净额的峰谷差。",
        table(
            ["品种", "规则", "类型", "笔数", "主情景", "两跳", "成本加压", "联合加压", "最大回撤", "状态"],
            (
                [
                    r["label"],
                    r["policy"],
                    r["group"],
                    m(r)["trades"],
                    *moneylist(m(r, k)["net"] for k in ("base", "double", "stress", "combined")),
                    money(m(r)["drawdown"]) if m(r)["valid"] else "中断",
                    judgement(r),
                ]
                for r in rows
            ),
        ),
        "## 盈利来自哪里",
        "三个半年均为留出期。近期观察使用 2026 年 7 月至 12 月 21 日，这段日期已用于上一轮研究。统计下界取 10 日和 20 日两种区块重采样总净额第 0.5 百分位中的较小值。",
        table(
            ["品种", "2025 上", "2025 下", "2026 上", "统计下界", "近期观察", "主情景解释"],
            (
                [
                    r["label"],
                    *(moneylist(m(r)["half"].values()) if m(r)["valid"] else ["中断"] * 3),
                    money(low(r)),
                    money(m(r, stage="seen")["net"]),
                    r["status"],
                ]
                for r in rows
            ),
        ),
        "## 成本拆分与反向对照",
        "毛利未扣交易成本。反向对照使用同一组提案时点，反向进场并独立处理止损。持续做多与做空对照在同样的可用时段参与，持仓天数可能不同。",
        table(
            ["品种", "毛利", "手续费", "滑点", "净额", "反向净额", "持续做多", "持续做空", "去最佳三天"],
            (
                [
                    r["label"],
                    *(moneylist(m(r)[x] for x in ("gross", "fees", "slip", "net")) if m(r)["valid"] else ["中断"] * 4),
                    *moneylist(r["test"]["controls"][k] for k in ("opposite", "long", "short")),
                    money(m(r)["trimmed"]) if m(r)["valid"] else "中断",
                ]
                for r in rows
            ),
        ),
        "## 持续性与可承担风险",
        "以下为主情景额外诊断，不参与选优。滚动 60 个交易日的窗口彼此重叠。保本跳数按固定手续费估算每边最多可承受的滑点。入场预算按每边两跳和项目费率估算。预算超限与实际亏损超限均以单手 998.66 元作参照，跨日策略没有在该额度强制止损。",
        table(
            ["品种", "60 日盈利窗口", "最差 60 日", "最差窗口起止", "保本跳数", "入场预算超限", "实际单笔亏损超限"],
            (risk_row(r) for r in rows),
        ),
        "## 各品种使用的规则与限制",
    ]
    for r in rows:
        fail = "、".join(ISSUES[k] for k in r["failed"]) or "留出期全部通过"
        main = m(r)
        note = (
            f"多头 {main['long']} 笔、空头 {main['trades'] - main['long']} 笔，胜率 {main['win'] / main['trades']:.1%}，"
            f"最大单笔亏损 {money(max(0, -main['worst']))} 元。"
            if main["valid"] and main["trades"]
            else "没有完整成交样本。"
        )
        blocks.extend(
            [
                f"### {r['label']} · {r['policy']}",
                f"{r['idea']}信号与退出时段为 {r['time']}。{note}",
                f"开发期比较 {r['train_n']} 条，{r['train_ok']} 条通过开发条件。最终选定规则在开发期净额 {money(r['fit'])} 元，2024 年净额 {money(r['check'])} 元。"
                + ("留出期未通过的条件包括" + fail + "。" if r["failed"] else "留出期通过全部预设条件。"),
            ]
        )
    blocks.extend(
        [
            "## 数据与适用范围",
            table(
                ["阶段", "品种交易日", "分钟数", "完整日盘", "具备高周期资料", "跨日断链", "异常夜盘"],
                (
                    [
                        TITLES[phase],
                        *[
                            f"{sum(v['quality'][k] for v in hist[phase].values()):,}"
                            for k in (
                                "days",
                                "minutes",
                                "full_days",
                                "daily_context",
                                "broken_links",
                                "irregular_nights",
                            )
                        ],
                    ]
                    for phase in SPLITS
                ),
            ),
            "开发从 2019 年开始，生猪从 2021 年有主力记录后开始。各日仅使用前一交易日对应的实际合约，跨月先按旧月平仓。时间严格分段，不读取信号时点之后的价格用于方向选择。历史主力表可能事后修订。",
            "费率是项目快照与压力假设，缺少逐日经纪账单。分钟线不能确认排队或涨跌停时的实际可成交量。跨日和隔夜研究允许超过日内风险预算，存在跳空、占资与保证金风险。报告只供研究，未接入模型评审或交易执行，历史盈利不能保证未来表现。",
        ]
    )
    return "\n\n".join(blocks) + "\n"


def risk_row(r):
    a = r["test"]["stability"]
    if not a:
        return [r["label"]] + ["中断"] * 6
    return [
        r["label"],
        f"{a['positive']} / {a['windows']}",
        money(a["worst_window"]),
        " 至 ".join(a["low_range"]),
        "—" if a["break_even"] is None else "零滑点仍亏" if a["break_even"] < 0 else f"{a['break_even']:.2f}",
        a["risk_above"],
        a["loss_above"],
    ]


def render(data):
    src = (HERE / "view.html.in").read_text()
    require(src.count("@@REPORT@@") == 1, "TEMPLATE")
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    return src.replace("@@REPORT@@", payload)


def files():
    data, hist, stocks = build()
    data["overview"] = overview(data)
    return {
        "report.md": markdown(data, hist, stocks),
        "report.html": render(data),
        "comparisons.csv": csv_text(
            "品种 代码 阶段 规则 规则代码 持有类型 最终选择 情景 交易日 路径完整 笔数 盈利笔数 毛利元 手续费元 滑点元 净额元 最大回撤元 最差交易元 最佳交易元".split(),
            comparisons(stocks, hist),
        ),
        "trades.csv": csv_text(
            "品种 规则代码 阶段 情景 合约 入场交易日 退出交易日 方向 毛利元 手续费元 滑点元 净额元 最差浮动估计元 止损 跳空 薄量".split(),
            trades(data),
        ),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for key, content in files().items():
        path = HERE / key
        if args.check:
            require(path.read_bytes() == content.encode(), "REPORT_CHANGED")
        else:
            path.write_bytes(content.encode())
        print(key, len(content.encode()))


if __name__ == "__main__":
    main()
