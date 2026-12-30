"""Cross-filterable local CSV tables. No K lines, absolute trade prices, provider output or user credentials."""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from io import StringIO

from spread_source import HERE, PRODUCTS, NAMES, DAYS, TIERS, YEARS, START, prior, market, read, require, publish
from spread_signals import DESIGN, KEYS, CASES
from spread_collect import assemble
from spread_eval import OUTPUT
from spread_increments import DEST
from spread_analysis import analyze, FAMILIES, locate
from spread_account import WALK, identity
from spread_labels import EXIT, CASELABEL, FAIL, TITLE, LEVELS, percent, amount, weakest, fixed_prefix
from swing_book import stamp

OVERVIEW = HERE / "attribution.json"
LINKS = HERE / "exports.json"
KEY = "品种 代码 检验编号 规则 预算比例 单笔上限元"
ECON = "笔数 胜率% 盈利因子 毛额元 手续费元 滑点元 薄量扣减元 净额元 收益率% 日末最大回撤元 最大回撤% 最差一笔元 去前三笔元 超限笔数 超限总额元 保证金不足笔数 未能定价"
STEPS = "raw fit held blocked capital granted band empty fills breach excess stressed_breach filled sample gross positive both ex3 median_net median_stress economic executable strong"
STEPS_LABEL = "规则信号 事前可负担 持仓冲突 超预算 保证金不足 进入撮合 超价带 无共同开盘 成交 超限笔数 超限总额元 加压超限笔数 有成交规则 至少30笔规则 毛正规则 净正规则 基础加压均正 两情景去前三笔均正 成交组净额中位元 加压净额中位元 经济通过 第二腿通过 扩展校正通过"
FILES = {
    "rules": "编号 类别 策略 持仓上限交易日 信号条件",
    "coverage": "品种 代码 首日 末日 主力合约数 主力切换 后月合约数 主力交易日 后月交易日 主力5分钟 后月5分钟 主力无量5分钟 后月无量5分钟 主力15分钟 后月15分钟 可判断日 可配对日 可看后月日 首个判断日 最后判断日 不同净值路径",
    "rolls": "品种 代码 交易日 旧主力 新主力 旧后月 新后月",
    "budgets": "品种 代码 类别 预算比例 上限元 规则数 不同信号日 一手风险P25元 一手风险P50元 一手风险P75元 一手风险P90元 "
    + STEPS_LABEL
    + " 未能定价 后续停止",
    "summary": KEY
    + " 参考样本 净额最高 信号 持仓拦截 预算拦截 价带拦截 无共同开盘 "
    + ECON
    + " 加压净额元 加压去前三笔元 2025年底前净额元 加压2025年底前净额元 15分钟净额元 第二腿不利净额元 最低单项元 最低730项元 最低2000项元 经济条件 再考虑第二腿 单项统计 730项校正 扩展校正 未过检查",
    "cases": KEY + " 情景 " + ECON + " 持仓交易日数 最高占用元 跳空笔数 低流动笔数 换月退出笔数 盘中不利估计超限笔数",
    "annual": KEY + " 年度 笔数 上半年元 下半年元 全年元 加压元 延迟元 第二腿不利成交元",
    "walk": "品种 代码 验证年 训练截至 资格数 采用编号 训练评分 笔数 净额元 加压元",
    "blocks": KEY + " 区块交易日 抽样次数 非正次数 5%下界元 校正730项下界元 校正2000项下界元",
    "increments": KEY
    + " 情景 保留笔数 新增笔数 新增净额元 挤掉笔数 挤掉净额元 相对千元变化元 相对相邻低档变化元 超限笔数变化 超限额变化元 回撤变化元 增量为正年数 去三大贡献元 去最大年度元 最低单项元 最低1200项元 最低2000项元 "
    + " ".join(str(y) + "变化元" for y in YEARS),
    "legs": KEY
    + " 双腿交易笔数 主腿净额元 第二腿净额元 合计盈利笔数 单腿抵消仍盈利笔数 第二腿额外不利滑点元 反向参照品种 同日信号持仓 同日相同方向 时段与方向均相同",
    "trades": KEY
    + " 实际规则 决策交易日 首腿方向 合约1 合约2 进入时刻 退出时刻 退出交易日 原因 开仓前权益元 风险限额元 计划风险元 保证金预留含开仓费元 峰值保证金元 手续费元 滑点元 首腿净额元 第二腿净额元 净额元 权益元 超预算",
    "signals": "品种 代码 交易日 编号 方向 合约1 合约2 一手计划风险元 保证金预留含开仓费元 仅按初始权益最低可负担档 资金检查前撮合状态",
}


def cny(row, fields):
    return [amount(row.get(k)) for k in fields.split()]


def econ(m):
    return [
        m["trades"],
        m["winrate"],
        m["factor"],
        *cny(m, "gross fee slip penalty net"),
        m["pct"],
        amount(m["dd"]),
        m["dd_pct"],
        amount(m["worst"]) if m["trades"] else None,
        amount(m["ex3"]),
        m["breach"],
        amount(m["excess"]),
        m["margin_call"],
        int(m["incomplete"]),
    ]


def circumstances(t, coverage, archive, p, info):
    ids = []
    later = set()
    first = last = None
    rolls = 0
    previous = None
    title = [NAMES[p], p]
    for d, s in prior.dates()[1][p].items():
        f = s[0]
        b = market.next_month(p, f, d)
        if ids and ids[-1] != f:
            t["rolls"].append([*title, d, ids[-1], f, previous, b])
            rolls += 1
        ids.append(f)
        later.add(b)
        previous = b
    for record in archive:
        day = record["day"]
        row = record["markets"].get(p)
        if not row:
            continue
        first = first or day
        last = day
        for key, e in row["signals"].items():
            k = next((v for v in TIERS if e["risk"] <= 100 * v), None)
            result = e["paths"]["base"]
            status = (
                {"band": "超出价带", "empty": "缺少开盘", "unresolved": "无法定价"}[result]
                if isinstance(result, str)
                else "有路径"
            )
            t["signals"].append(
                [
                    *title,
                    day,
                    key,
                    "多" if e["side"] > 0 else "空",
                    *e["months"],
                    *([""] if len(e["months"]) == 1 else []),
                    amount(e["risk"]),
                    amount(e["reserve"]),
                    percent(k) if k else "均超限",
                    status,
                ]
            )
    facts = Counter(coverage)
    t["coverage"].append(
        [
            *title,
            next(iter(prior.dates()[1][p])),
            DAYS[-1],
            len(set(ids)),
            rolls,
            len(later),
            *[
                facts[k]
                for k in "main_days later_days main_5m later_5m main_empty_5m later_empty_5m main_bars later_bars ready pair_ready curve_ready".split()
            ],
            first,
            last,
            info["different_curves"],
        ]
    )
    for name in ("all", *FAMILIES):
        for row in info["capacity"][name]:
            vals = []
            for k in STEPS.split():
                v = row["signals" if k == "raw" else k]
                vals.append(amount(v) if k in ("excess", "median_net", "median_stress") else v)
            t["budgets"].append(
                [
                    *title,
                    FAMILIES.get(name, "全部"),
                    percent(row["tier"]),
                    row["tier"],
                    row["rules"],
                    row["distinct_dates"],
                    *cny(row, "q25 q50 q75 q90"),
                    *vals,
                    row["unresolved"],
                    row["stopped"],
                ]
            )


def profile(t, archive, p, tag, v, section, inc):
    code = v["key"]
    core = [NAMES[p], p, tag, TITLE[code], percent(v["tier"]), v["tier"]]
    a = v["metrics"]["base"]
    s = v["metrics"]["stress"]
    grade = v["gate"]
    chosen = section["selection"]
    phases = Counter(a["stages"])
    t["summary"].append(
        [
            *core,
            int(tag == chosen["ref"]),
            int(tag == chosen["net"]),
            a["signals"],
            a["held"],
            phases["budget"],
            phases["band"],
            phases["empty"],
            *econ(a),
            amount(s["net"]),
            amount(s["ex3"]),
            amount(fixed_prefix(a)),
            amount(fixed_prefix(s)),
            amount(v["metrics"]["quarter"]["net"]),
            amount(v["metrics"]["legging"]["net"]),
            *[amount(weakest(v, k)) for k in ("low", "corrected", "joint")],
            *[int(grade[k]) for k in LEVELS],
            " / ".join(FAIL[k] for k in grade["failed"]),
        ]
    )
    for y, n in sorted(a["counts"].items()):
        t["annual"].append(
            [
                *core,
                y,
                n,
                *cny(a["halves"], y + "H1 " + y + "H2"),
                *[amount(v["metrics"][k]["annual"][y]) for k in ("base", "stress", "delay", "legging")],
            ]
        )
    for k in CASES:
        m = v["metrics"][k]
        t["cases"].append(
            [
                *core,
                CASELABEL[k],
                *econ(m),
                m["exposed"],
                amount(m["peak_margin"]),
                m["gaps"],
                m["thin"],
                m["exits"].get("roll", 0),
                m["intraday_over"],
            ]
        )
    for q in v["blocks"]:
        t["blocks"].append([*core, q["width"], q["draws"], q["below"], *cny(q, "low corrected joint")])
    if tag in inc:
        for case in ("base", "stress"):
            o = inc[tag][case]
            t["increments"].append(
                [
                    *core,
                    CASELABEL[case],
                    o["kept"],
                    o["added"],
                    amount(o["added_net"]),
                    o["displaced"],
                    amount(o["displaced_net"]),
                    amount(o["delta"]),
                    amount(v["step"][case]["delta"]),
                    o["breach"],
                    amount(o["excess_change"]),
                    amount(o["dd"]),
                    o["positive_years"],
                    *cny(o, "ex3 exyear low corrected joint"),
                    *[amount(o["annual"].get(str(y), 0)) for y in YEARS],
                ]
            )
    if tag in section["legs"]:
        u = section["legs"][tag]
        t["legs"].append(
            [
                *core,
                u["dual"],
                *cny(u, "first second"),
                u["positive"],
                u["offset"],
                amount(u["impact"]),
                u["peer"],
                u["same_day"],
                u["same_position"],
                u["mirror"],
            ]
        )
    cash = START
    for order in v["ledger"]:
        k, _, _, before, cap, net, fee, slip = order
        i, j, event, path, nets = locate(archive, p, v, order)
        require(before == cash, "EQUITY_CHAIN")
        cash += net
        t["trades"].append(
            [
                *core,
                k,
                DAYS[i],
                "多" if event["side"] > 0 else "空",
                event["months"][0],
                event["months"][1] if len(nets) == 2 else "",
                stamp(path["start"]),
                stamp(path["end"]),
                DAYS[j],
                EXIT[path["reason"]],
                *[
                    amount(x)
                    for x in (
                        before,
                        cap,
                        event["risk"],
                        event["reserve"],
                        path["margin"],
                        fee,
                        slip,
                        nets[0],
                        nets[1] if len(nets) == 2 else None,
                        net,
                        cash,
                    )
                ],
                int(-net > cap),
            ]
        )
    require(cash - START == a["net"], "NET_EXPORT")


def tables(archive, products, stats, inc, overview):
    t = {f: [] for f in FILES}
    for k in KEYS:
        rule = DESIGN[k]
        t["rules"].append([k, FAMILIES[k[0]], TITLE[k], rule[2], rule[3]])
    for p in PRODUCTS:
        info = overview[p]
        circumstances(t, stats[p], archive, p, info)
        scores = products[p]["scores"]
        for tag in [identity(k, b) for k in KEYS for b in TIERS] + [WALK]:
            profile(t, archive, p, tag, scores[tag], info, inc[p])
        for y, rule in sorted(products[p]["choices"].items()):
            val = scores[WALK]["metrics"]
            t["walk"].append(
                [
                    NAMES[p],
                    p,
                    y,
                    rule["training_end"],
                    rule["eligible"],
                    rule["pick"] or "空仓",
                    rule["score"],
                    val["base"]["counts"][y],
                    amount(val["base"]["annual"][y]),
                    amount(val["stress"]["annual"][y]),
                ]
            )
    return t


def encode(name, rows):
    text = StringIO()
    writer = csv.writer(text, lineterminator="\n")
    heads = FILES[name].split()
    require(len(set(heads)) == len(heads), "REPEATED_COLUMN_" + name)
    writer.writerow(heads)
    for r in rows:
        require(len(heads) == len(r), "SHAPE_" + name)
        writer.writerow(r)
    return text.getvalue().encode("utf-8-sig")


def run(check=False):
    archive = assemble(True)
    products = read(OUTPUT)["products"]
    stats = read(HERE / "collection.json")["coverage"]
    inc = read(DEST)["rows"]
    overview = analyze(archive, products)
    publish(OVERVIEW, overview, check)
    counts = {}
    for name, rows in tables(archive, products, stats, inc, overview).items():
        publish(HERE / (name + ".csv"), encode(name, rows), check)
        counts[name] = len(rows)
    publish(LINKS, counts, check)
    print(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
