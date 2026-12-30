"""Flat, readable tables for drill-downs, with explicit money, costs and dates."""

from __future__ import annotations
import argparse
from collections import Counter
import csv
from io import StringIO
from statistics import median
from medium_source import (
    HERE,
    PRODUCTS,
    CASES,
    YEARS,
    DAYS,
    START,
    start,
    month,
    read,
    publish,
    require,
)
from medium_labels import MARKETS, TYPES, EXITS, REGIMES, SCENARIOS, REASONS, title, cny, point
from medium_eval import results, CONTROL_NAMES
from medium_choose import filename
from medium_pairs import FILE as PAIR_FILE, LABELS as PAIR_TITLES
from medium_watch import FILE as WATCH_FILE, MODES, MOVES, SINGLE, COMMON

WATCH = dict(zip((*SINGLE, COMMON), ("聚丙烯回摆", "玉米收复", "燃料油相对聚丙烯重试", "三条共用资金"), strict=True))
TREATMENTS = dict(zip(MODES, ("原历史对照", "统一起点", "高波动暂停"), strict=True))
CONTROLS = dict(zip(CONTROL_NAMES, ("每日判断", "每周八日", "每日八日", "免单笔预算诊断"), strict=True))
HEAD = "编号 品种 代码 规则 名称 保护依据 "
STATS = "首日 末日 笔数 多头笔数 胜率百分比 盈利因子 累计收益百分比 毛额元 手续费元 滑点元 薄量扣减元 净额元 日末最大回撤元 回撤百分比 最差笔元 最佳笔元 去前三笔元 峰值保证金元 累计跨日数 占用交易日数 保护退出 换月退出 到期退出 年度收尾 其他退出 超预算开仓 实际超限 保证金缺口"
FLOWS = "决策日 可判品种日 原始信号 未触发 占仓日 持仓跳过 预算拦截 保证金拦截 同日冲突 价格越界 无量 开仓"
ALLYEARS = " ".join(str(y) + "元" for y in YEARS)
COLUMNS = {
    "summary": HEAD
    + STATS
    + " 加压元 加压去前三笔元 延迟元 延迟并加压元 至2025年末元 至2025年末加压元 去最佳年元 盈利年数 盈利半年数 经济条件 完整通过 未通过原因",
    "signals": HEAD + FLOWS,
    "yearly": HEAD + "年份 实际选用 成交 毛额元 手续费元 滑点元 净额元 加压元 延迟元 最高单笔贡献元 年末权益元",
    "cases": HEAD + "情景 " + STATS + " " + ALLYEARS,
    "controls": HEAD + "对照 情景 " + STATS + " " + ALLYEARS,
    "holding": HEAD
    + "主方案笔数 采用中期 持仓跨日中位数 满八日 确实超过八日 触及三十二日 同入场净额元 同入场八日净额元 中期增量元 同入场退出K线相同 改善 变差 持平 独立八日笔数 独立八日净额元 加压八日净额元",
    "turnover": HEAD
    + "判断方案 周笔数 日笔数 周毛额元 日毛额元 毛额差元 周成本元 日成本元 节省成本元 周净额元 日净额元 净额差元 周加压元 日加压元",
    "regimes": HEAD + "入场波动状态 成交 毛额元 成本元 净额元 去前三笔元 实际超限 " + ALLYEARS,
    "trades": HEAD
    + "序号 交易品种 实际规则 实际保护 合约 方向 信号截止 入场交易日 入场北京时间 退出交易日 退出北京时间 持仓上限 跨日数 状态 退出原因 入场前权益元 预算元 风险估计元 预留开仓资金元 毛额元 开仓费元 平仓费元 开仓滑点元 平仓滑点元 净额元 退出后权益元 跳过止损 超限 薄量",
    "bootstrap": HEAD + "交易日块长 重抽次数 非正次数 单项下界元 二百二十项下界元 千项下界元",
    "selection": "年份 训练截至 代码 规则 保护依据 交易数 年最少笔数 盈利年数 净额元 加压元 延迟元 去三笔元 基础超限 加压超限 延迟超限 最弱净额元 入选",
    "coverage": "年份 代码 品种 交易日 换月 预热 其他跳过 可判断 周初可判断 主力5分钟 主力15分钟 主力5分钟无量 路径合计 5与15分钟配对 现金差异 跳空标记差异",
    "rolls": "交易日 代码 品种 原交割月 新交割月",
    "pairs": "组合 依据 保护依据 情景 可选配对 时段冲突 预算拦截 组数 双腿成交 仅一腿 一腿净额元 总腿数 多腿贡献元 空腿贡献元 后续单腿净额元 毛额元 手续费元 滑点元 薄量扣减元 净额元 日末最大回撤元 去前三组元 盈利组 超限 保证金缺口 "
    + ALLYEARS,
    "pair-legs": "组合 保护依据 序号 交易日 拟多品种 拟空品种 结果 成交合约 方向 入场北京时间 退出交易日 退出北京时间 退出原因 单腿毛额元 单腿手续费元 单腿滑点元 单腿净额元 整组风险元 整组预算元 整组净额元",
    "watches": "观察策略 方案 成本口径 同期过滤差额元 原有成交减少笔数 减少的净额元 腾出新成交笔数 新增净额元 "
    + STATS
    + " "
    + ALLYEARS,
    "watch-changes": "观察策略 成本口径 变化 实际规则 入场日期 退出日期 合约及方向 净额元",
    "baseline": "代码 保护依据 方向 情景 " + STATS,
}


def fmt(v, *fields):
    return [cny(v[k]) for k in fields]


def years(a):
    return [cny(a.get(str(y))) for y in YEARS]


def stats(a):
    e = Counter(a["exits"])
    return [
        a["first"],
        a["last"],
        a["trades"],
        a["long"],
        a["winrate"],
        a["factor"],
        a["pct"],
        *fmt(a, "gross", "fee", "slip", "penalty", "net", "dd"),
        a["dd_pct"],
        *fmt(a, "worst", "best", "ex3", "peak_margin"),
        a["overnights"],
        a["exposed"],
        e["stop"],
        e["roll"],
        e["time"],
        e["cut"],
        sum(v for k, v in e.items() if k not in ("stop", "roll", "time", "cut")),
        a["over_cap"],
        a["breach"],
        a["margin_call"],
    ]


def name(k, item):
    p, r, h = [item[z] for z in ("product", "idea", "stop")]
    return [k, MARKETS[p], p, r, title(p, r), TYPES[h]]


def prefix(v):
    return sum(vv for yr, vv in v["annual"].items() if yr < "2026")


def ledger(tables, k, item):
    head = name(k, item)
    counts = item["metrics"]
    a = counts["base"]
    stress = counts["stress"]
    g = item.get("gate")
    ok = (
        (int(g["economic"]), int(g["strong"]), "、".join(REASONS[x] for x in g["failed"]))
        if g
        else ("", "", "年度对照")
    )
    tables["summary"].append(
        [
            *head,
            *stats(a),
            *fmt(stress, "net", "ex3"),
            cny(counts["delay"]["net"]),
            cny(counts["combined"]["net"]),
            cny(prefix(a)),
            cny(prefix(stress)),
            cny(a["net"] - max(a["annual"].values())),
            sum(t > 0 for t in a["annual"].values()),
            sum(t > 0 for t in a["halves"].values()),
            *ok,
        ]
    )
    f = Counter(a["stages"])
    keys = "decisions available signals idle occupied held budget capital conflicts band empty trades".split()
    tables["signals"].append([*head, *[f[t] for t in keys]])
    for case in CASES:
        z = counts[case]
        tables["cases"].append([*head, SCENARIOS[case], *stats(z), *years(z["annual"])])
    trades = item["orders"]
    equity = START
    for yr, v in sorted(a["annual"].items()):
        selected = item["choices"].get(yr) or "空仓" if "choices" in item else k
        part = [t for t in trades if DAYS[t["begin"]][:4] == yr]
        gross = sum(t["gross"] for t in part)
        fee = sum(t["fee_in"] + t["fee_out"] for t in part)
        slip = sum(t["slip_in"] + t["slip_out"] for t in part)
        require(len(part) == a["counts"][yr] and gross - fee - slip == v == sum(t["net"] for t in part), "ANNUAL")
        equity += v
        tables["yearly"].append(
            [
                *head,
                yr,
                selected,
                len(part),
                cny(gross),
                cny(fee),
                cny(slip),
                cny(v),
                cny(stress["annual"][yr]),
                cny(counts["delay"]["annual"][yr]),
                cny(max([0] + [t["net"] for t in part])),
                cny(equity),
            ]
        )
    for num, t in enumerate(trades, 1):
        i, j = t["begin"], t["end"]
        tables["trades"].append(
            [
                *head,
                num,
                t["p"],
                t["rule"],
                TYPES[t["stop"]],
                t["contract"],
                "多" if t["side"] > 0 else "空",
                DAYS[i - 1] + " 15:00",
                DAYS[i],
                point(t["entry"]),
                DAYS[j],
                point(t["exit"]),
                8 if t["fast"] else 32,
                j - i,
                REGIMES[t["regime"]],
                EXITS[t["why"]],
                *fmt(t, "before", "cap", "risk", "reserve", "gross", "fee_in", "fee_out", "slip_in", "slip_out", "net"),
                cny(t["before"] + t["net"]),
                t["gap"],
                t["breach"],
                t["thin"],
            ]
        )
    for reg, label in REGIMES.items():
        subset = [t for t in trades if t["regime"] == reg]
        gross = sum(t["gross"] for t in subset)
        total = sum(t["net"] for t in subset)
        erased = sum(sorted((t["net"] for t in subset if t["net"] > 0), reverse=True)[:3])
        tables["regimes"].append(
            [
                *head,
                label,
                len(subset),
                cny(gross),
                cny(gross - total),
                cny(total),
                cny(total - erased),
                sum(t["breach"] for t in subset),
                *[
                    cny(sum(t["net"] for t in subset if DAYS[t["begin"]].startswith(str(y))))
                    if str(y) in a["annual"]
                    else ""
                    for y in YEARS
                ],
            ]
        )
    for b in item.get("bounds", []):
        tables["bootstrap"].append([*head, b["width"], b["draws"], b["below"], *fmt(b, "low", "corrected", "joint")])


def contrasts(tables, k, item):
    head = name(k, item)
    m = item["metrics"]
    a = m["base"]
    variants = item["controls"]
    for key in CONTROL_NAMES:
        for case, z in variants[key].items():
            tables["controls"].append([*head, CONTROLS[key], SCENARIOS[case], *stats(z), *years(z["annual"])])
    b = item["matched"]
    lengths = [t["end"] - t["begin"] for t in item["orders"]]
    q = variants["quick"]["base"]
    tables["holding"].append(
        [
            *head,
            len(lengths),
            b["slow"],
            median(lengths) if lengths else "",
            sum(n >= 8 for n in lengths),
            sum(n > 8 for n in lengths),
            sum(n >= 32 for n in lengths),
            cny(a["net"]),
            cny(b["same_fast"]),
            cny(b["advantage"]),
            b["unchanged"],
            b["better"],
            b["worse"],
            b["equal"],
            q["trades"],
            cny(q["net"]),
            cny(variants["quick"]["stress"]["net"]),
        ]
    )
    for label, w, d in (("原持有期", m, variants["daily"]), ("统一八日", variants["quick"], variants["daily_quick"])):
        x, y = w["base"], d["base"]
        tables["turnover"].append(
            [
                *head,
                label,
                x["trades"],
                y["trades"],
                *map(
                    cny,
                    [
                        x["gross"],
                        y["gross"],
                        x["gross"] - y["gross"],
                        x["fee"] + x["slip"],
                        y["fee"] + y["slip"],
                        y["fee"] + y["slip"] - x["fee"] - x["slip"],
                        x["net"],
                        y["net"],
                        x["net"] - y["net"],
                        w["stress"]["net"],
                        d["stress"]["net"],
                    ],
                ),
            ]
        )


def selection(t):
    for y in YEARS[2:]:
        x = read(filename(y))
        for p, branch in x["products"].items():
            for key, z in branch["tests"].items():
                idea, stop = key.split("/")
                t["selection"].append(
                    [
                        y,
                        x["through"],
                        p,
                        idea,
                        TYPES[stop],
                        z["trades"],
                        z["min_count"],
                        z["positive_years"],
                        *fmt(z, "net", "stress", "delay", "ex3"),
                        *z["breaches"],
                        cny(z["score"]),
                        int(branch["selection"] == [idea, stop]),
                    ]
                )


def paired(t, books):
    for name, group in books.items():
        k, h = name.split("/")
        for case in CASES:
            m = group[case]["stats"]
            r = Counter(m["reasons"])
            t["pairs"].append(
                [
                    name,
                    PAIR_TITLES[k],
                    TYPES[h],
                    SCENARIOS[case],
                    r["possible_pairs"],
                    r["asynchronous_pairs"],
                    r["budget"],
                    m["episodes"],
                    m["complete"],
                    m["single"],
                    cny(m["single_net"]),
                    m["legs"],
                    *fmt(m, "long_net", "short_net", "tail", "gross", "fee", "slip", "penalty", "net", "dd", "ex3"),
                    m["wins"],
                    m["breach"],
                    m["margin_call"],
                    *years(m["annual"]),
                ]
            )
        for ix, e in enumerate(group["base"]["episodes"], 1):
            for leg in e["legs"]:
                details = (
                    "双腿成交"
                    if not e["misses"]
                    else "单腿成交，另一腿" + ("越界" if "band" in e["misses"].values() else "无量")
                )
                t["pair-legs"].append(
                    [
                        name,
                        TYPES[h],
                        ix,
                        DAYS[e["begin"]],
                        *e["names"],
                        details,
                        leg["s"],
                        "多" if leg["side"] == 1 else "空",
                        point(leg["entry"]),
                        DAYS[leg["end"]],
                        point(leg["exit"]),
                        EXITS[leg["reason"]],
                        *fmt(leg, "gross", "fee", "slip", "net"),
                        *fmt(e, "risk", "cap", "net"),
                    ]
                )


def watch(t, source):
    for mode in MODES:
        for case in MOVES:
            for key, label in WATCH.items():
                a = source[mode][case][key]
                m = a["metric"]
                if mode == "avoid":
                    v = a["changes"]
                    added = v["newly_available"]
                    lost = v["excluded"]
                    ch = [cny(v["delta"]), lost["count"], cny(lost["net"]), added["count"], cny(added["net"])]
                    prev = source["aligned"][case][key]["events"]
                    next_ = a["events"]
                    items = [("减少", prev, next_), ("新增", next_, prev)]
                    for kind, base, other in items:
                        for which in sorted(base.keys() - other.keys()):
                            name, d, end, flag, net = base[which]
                            t["watch-changes"].append(
                                [label, SCENARIOS[case], kind, WATCH[name], d, end, which, cny(net)]
                            )
                else:
                    ch = [""] * 5
                t["watches"].append([label, TREATMENTS[mode], SCENARIOS[case], *ch, *stats(m), *years(m["annual"])])


def coverage(t):
    data = read(HERE / "coverage.json")["years"]
    for y in YEARS:
        for p in PRODUCTS:
            x = Counter(data[str(y)][p])
            t["coverage"].append(
                [
                    y,
                    p,
                    MARKETS[p],
                    x["days"],
                    x["rolls"],
                    x["warm"],
                    x["skip"],
                    x["ready"],
                    x["weekly"],
                    x["five"],
                    x["five"] // 3,
                    x["zero"],
                    x["paths"],
                    x["paired"],
                    x["economic_change"],
                    x["gap_change"],
                ]
            )
    for p in PRODUCTS:
        for i in range(start(p) + 1, len(DAYS)):
            if month(p, i) != month(p, i - 1):
                t["rolls"].append([DAYS[i], p, MARKETS[p], month(p, i - 1), month(p, i)])


def encode(name, rows):
    header = COLUMNS[name].split()
    require(len(header) == len(set(header)), "DUP_HEADER_" + name)
    temp = StringIO()
    writer = csv.writer(temp, lineterminator="\n")
    writer.writerow(header)
    for r in rows:
        require(len(r) == len(header), "BAD_WIDTH_" + name + "_" + str(len(r)) + "_" + str(len(header)))
        writer.writerow(r)
    return temp.getvalue().encode("utf-8-sig")


def tables_for(data):
    out = {name: [] for name in COLUMNS}
    for k, a in data["primary"].items():
        ledger(out, k, a)
        contrasts(out, k, a)
    for key, item in data["annual"].items():
        ledger(out, key + "/annual", item)
    for key, group in data["controls"].items():
        product, idea, stop = key.split("/")
        for case, m in group.items():
            out["baseline"].append([product, TYPES[stop], title(product, idea), SCENARIOS[case], *stats(m)])
    return out


def export(check=False):
    t = tables_for(results())
    selection(t)
    paired(t, read(PAIR_FILE))
    watch(t, read(WATCH_FILE))
    coverage(t)
    sizes = {k: len(v) for k, v in t.items()}
    for key, expected in dict(
        summary=230,
        yearly=1360,
        cases=2300,
        selection=800,
        rolls=275,
        coverage=60,
        watches=24,
        pairs=80,
        controls=1760,
        holding=220,
        turnover=440,
        baseline=80,
        regimes=690,
    ).items():
        require(sizes[key] == expected, "TABLE_" + key)
    for k, rows in t.items():
        publish(HERE / (k + ".csv"), encode(k, rows), check)
    publish(HERE / "exports.json", sizes, check)
    print("tables", sizes)


if __name__ == "__main__":
    cmd = argparse.ArgumentParser()
    cmd.add_argument("--check", action="store_true")
    export(cmd.parse_args().check)
