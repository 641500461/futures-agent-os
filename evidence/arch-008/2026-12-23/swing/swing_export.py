"""CSV tables with account scopes separated. All public amounts are yuan, ledger data are integer fen."""

from __future__ import annotations
import argparse
import csv
from decimal import Decimal
from io import StringIO
from collections import Counter

from swing_base import HERE, PRODUCTS, SCOPES, NAMES, YEARS, START, CASES, read, require, publish, src
from swing_rules import POOLS
from swing_book import FIXED, stamp, summary, operate
from swing_labels import SCENARIOS, MODE, REASONS, STATUS, BAD_TRAIN, label, level, reason
from swing_eval import EVALUATION, TIMING, get_studies, names
from swing_tape import read_product
from swing_statistics import total_years, total_trades


def cash(fen):
    return "" if fen is None else f"{Decimal(fen) / 100:.2f}"


def csvbytes(rows):
    h = StringIO(newline="")
    width = len(rows[0])
    require(len(set(rows[0])) == width and all(len(r) == width for r in rows), "TABLE_WIDTH")
    csv.writer(h, lineterminator="\n").writerows(rows)
    return h.getvalue().encode("utf-8-sig")


def totals(ev):
    frame = [
        [
            "品种",
            "代码",
            "口径",
            "规则",
            "标识",
            "起始年",
            "主情景笔数",
            "平均跨交易日数",
            "胜率%",
            "盈利因子",
            "毛利元",
            "手续费元",
            "滑点元",
            "净额元",
            "收益率%",
            "日末回撤元",
            "回撤%",
            "最大单笔亏损元",
            "超预算信号已入场",
            "实际超限",
            "盈利年数",
            "盈利半年数",
            "去最佳三笔元",
            "两跳元",
            "成本加压元",
            "推迟一根元",
            "延迟并加压元",
            "提前退出元",
            "延后退出元",
            "反向元",
            "薄量元",
            "2025年起笔数",
            "2025年起净额元",
            "2025年起加压元",
            "10日下界元",
            "20日下界元",
            "10日总校正元",
            "20日总校正元",
            "结论",
            "未过项目或分段进度",
        ]
    ]
    detail = [
        [
            "品种",
            "代码",
            "口径",
            "规则",
            "标识",
            "情景",
            "起始交易日",
            "截止交易日",
            "初始资金元",
            "结束资金元",
            "交易日",
            "笔数",
            "多单",
            "盈利笔数",
            "胜率%",
            "盈利因子",
            "毛利元",
            "手续费元",
            "滑点元",
            "薄量扣减元",
            "净额元",
            "收益率%",
            "日末回撤元",
            "回撤%",
            "持仓跨日次数",
            "跳空止损",
            "同根双触",
            "薄量",
            "实际超限",
            "保证金峰值代理元",
            "保证金缺口",
            "剔除最佳三笔元",
            "日均收益除标准差",
        ]
    ]
    years = [
        [
            "品种",
            "代码",
            "口径",
            "规则",
            "标识",
            "年份",
            "主情景笔数",
            "上半年元",
            "下半年元",
            "全年净额元",
            "全年加压元",
            "全年延迟元",
            "全年联合加压元",
        ]
    ]
    stages = [
        [
            "品种",
            "代码",
            "口径",
            "规则",
            "标识",
            "交易日",
            *STATUS.values(),
            "换月平仓",
            "止损",
            "止盈",
            "到期退出",
            "年末退出",
        ]
    ]
    references = [
        [
            "品种",
            "代码",
            "口径",
            "对照",
            "标识",
            "情景",
            "笔数",
            "持仓跨日次数",
            "手续费元",
            "滑点元",
            "净额元",
            "日末回撤元",
            "风险超限",
        ]
    ]
    for p in PRODUCTS:
        for q in SCOPES:
            selected = ev["results"][q][p]
            for method in names(p):
                t = selected["trials"][method]
                m = t["metrics"]
                b = m["base"]
                limits = t.get("bounds", [])
                z = [NAMES[p], p, MODE[q], label(method), method]
                frame.append(
                    [
                        *z,
                        b["first"][:4],
                        b["trades"],
                        round(b["overnights"] / b["trades"], 2) if b["trades"] else "",
                        b["winrate"],
                        b["factor"],
                        *[cash(b[k]) for k in ("gross", "fee", "slip", "net")],
                        b["pct"],
                        cash(b["dd"]),
                        b["dd_pct"],
                        cash(min(0, b["worst"])),
                        b["over_cap"],
                        b["breach"],
                        sum(a > 0 for a in b["annual"].values()),
                        sum(a > 0 for a in b["halves"].values()),
                        cash(b["ex3"]),
                        *[cash(m[c]["net"]) for c in CASES[1:]],
                        total_trades(b, 2025),
                        cash(total_years(b, 2025)),
                        cash(total_years(m["stress"], 2025)),
                        *([cash(v[k]) for k in ("low", "joint") for v in limits] if limits else [""] * 4),
                        level(t),
                        reason(t),
                    ]
                )
                for case in CASES:
                    x = m[case]
                    detail.append(
                        [
                            *z,
                            SCENARIOS[case],
                            x["first"],
                            x["last"],
                            cash(START),
                            cash(START + x["net"]),
                            x["n"],
                            x["trades"],
                            x["long"],
                            x["wins"],
                            x["winrate"],
                            x["factor"],
                            *[cash(x[k]) for k in ("gross", "fee", "slip", "penalty", "net")],
                            x["pct"],
                            cash(x["dd"]),
                            x["dd_pct"],
                            x["overnights"],
                            x["gaps"],
                            x["ties"],
                            x["thin"],
                            x["breach"],
                            cash(x["peak_margin"]),
                            x["margin_call"],
                            cash(x["ex3"]),
                            x["score"],
                        ]
                    )
                stages.append(
                    [
                        *z,
                        b["n"],
                        *[b["stages"].get(k, 0) for k in STATUS],
                        *[b["exits"].get(k, 0) for k in ("roll", "stop", "target", "time", "cut")],
                    ]
                )
                for y in sorted(b["annual"]):
                    years.append(
                        [
                            *z,
                            y,
                            b["counts"][y],
                            cash(b["halves"][y + "H1"]),
                            cash(b["halves"][y + "H2"]),
                            *[cash(m[c]["annual"][y]) for c in ("base", "stress", "delay", "combined")],
                        ]
                    )
            for name in FIXED:
                for case in ("base", "stress"):
                    u = selected["controls"][name][case]
                    references.append(
                        [
                            NAMES[p],
                            p,
                            MODE[q],
                            label(name),
                            name,
                            SCENARIOS[case],
                            u["trades"],
                            u["overnights"],
                            cash(u["fee"]),
                            cash(u["slip"]),
                            cash(u["net"]),
                            cash(u["dd"]),
                            u["breach"],
                        ]
                    )
    return dict(summary=frame, scenarios=detail, yearly=years, filters=stages, controls=references)


def decisions(ev, frozen):
    windows = [
        [
            "品种",
            "代码",
            "口径",
            "方法",
            "评估年",
            "训练截止",
            "所选规则",
            "所选标识",
            "笔数",
            "净额元",
            "加压净额元",
            "延迟净额元",
            "联合加压元",
        ]
    ]
    training = [
        [
            "品种",
            "口径",
            "评估年",
            "训练截止年",
            "规则",
            "笔数",
            "主情景元",
            "成本加压元",
            "延迟元",
            "最弱得分",
            "本品种未通过项目",
            "其他九品种达标数",
            "其他九品种得分中位数",
            "本品种选定",
            "其他九品种选定",
        ]
    ]
    for y, d in frozen.items():
        for p in PRODUCTS:
            for q in SCOPES:
                chosen = d["choices"][q][p]
                for key in POOLS[p]:
                    v = d["evaluations"][q][p][key]
                    f = chosen["neighbors"].get(key, {})
                    training.append(
                        [
                            NAMES[p],
                            MODE[q],
                            y,
                            d["through"],
                            label(key),
                            v["trials"]["base"]["trades"],
                            *[cash(v["trials"][k]["net"]) for k in ("base", "stress", "delay")],
                            v["score"],
                            "、".join(BAD_TRAIN[x] for x in v["failed"]),
                            f.get("n"),
                            f.get("median"),
                            int(chosen["own"] == key),
                            int(chosen["external"] == key),
                        ]
                    )
                for kind in ("own", "external", "stage"):
                    if kind == "stage" and y < 2024:
                        continue
                    t = ev["results"][q][p]["trials"][kind]
                    m = t["metrics"]
                    key = t["choices"][str(y)]
                    windows.append(
                        [
                            NAMES[p],
                            p,
                            MODE[q],
                            label(kind),
                            y,
                            2023 if kind == "stage" else y - 1,
                            label(key),
                            key,
                            m["base"]["counts"][str(y)],
                            *[cash(m[k]["annual"][str(y)]) for k in ("base", "stress", "delay", "combined")],
                        ]
                    )
    combined = [
        [
            "口径",
            "方法",
            "情景",
            "起始资金总额元",
            "净额元",
            "收益率%",
            "日末回撤元",
            "盈利品种数",
            "最高贡献品种",
            "去最高贡献元",
            *map(str, YEARS),
        ]
    ]
    for scope, methods in ev["pools"].items():
        for name, results in methods.items():
            for c, x in results.items():
                combined.append(
                    [
                        MODE[scope],
                        label(name),
                        SCENARIOS[c],
                        cash(len(PRODUCTS) * START),
                        cash(x["net"]),
                        x["pct"],
                        cash(x["dd"]),
                        x["contributors"],
                        NAMES[x["top"]],
                        cash(x["other"]),
                        *[cash(x["annual"].get(str(y))) for y in YEARS],
                    ]
                )
    return dict(choices=windows, training=training, combined=combined)


def trades(ev):
    rows = [
        [
            "品种",
            "代码",
            "口径",
            "规则",
            "标识",
            "实际执行规则",
            "实际标识",
            "合约",
            "方向",
            "开仓交易日",
            "开仓时刻",
            "平仓交易日",
            "平仓时刻",
            "离场",
            "跨交易日数",
            "止损收紧次数",
            "跳空止损",
            "同根双触",
            "薄量",
            "持有K线数",
            "毛利元",
            "开仓费元",
            "平仓费元",
            "开滑点元",
            "平滑点元",
            "净额元",
            "开仓前权益元",
            "平仓后权益元",
            "单笔上限元",
            "事前风险元",
            "预留资金元",
            "持仓保证金峰值代理元",
            "最差不利变动元",
        ]
    ]
    roll = [
        [
            "品种",
            "代码",
            "换月交易日",
            "旧合约",
            "新合约",
            "独立一手各策略在旧月退出笔数",
            "预算限制各策略在旧月退出笔数",
        ]
    ]
    pace = src.Pacer()
    for p in PRODUCTS:
        frames = read_product(p)
        changes = Counter()
        for q in SCOPES:
            for method in names(p):
                t = ev["results"][q][p]["trials"][method]
                policy = {int(y): k for y, k in t["choices"].items()} if "choices" in t else method
                subset = [r for r in frames if r.year >= min(policy)] if isinstance(policy, dict) else frames
                a = operate(p, subset, policy, q)
                require(summary(a) == t["metrics"]["base"], "REPORT_REPLAY")
                for v in a.orders:
                    b, f = v.leg, v.priced
                    day = a.days[v.end]
                    if v.month != subset[v.end].symbol:
                        changes[day, q] += 1
                    applied = v.rule
                    if method == "consensus":
                        applied = method
                    rows.append(
                        [
                            NAMES[p],
                            p,
                            MODE[q],
                            label(method),
                            method,
                            label(applied),
                            applied,
                            v.month,
                            "多" if v.side == 1 else "空",
                            a.days[v.begin],
                            stamp(b.start_minute),
                            day,
                            stamp(b.end_minute),
                            REASONS[b.reason],
                            v.end - v.begin,
                            b.moves,
                            b.gap,
                            b.tie,
                            b.thin,
                            b.bars,
                            *[
                                cash(z)
                                for z in (
                                    sum(b.marks),
                                    f.fee_in,
                                    f.fee_out,
                                    f.slip_in,
                                    f.slip_out,
                                    f.net,
                                    v.before,
                                    v.before + f.net,
                                    v.cap,
                                    v.risk,
                                    v.reserved,
                                    b.margin,
                                    b.worst,
                                )
                            ],
                        ]
                    )
            pace.pace()
        for prev, r in zip(frames, frames[1:]):
            if prev.symbol != r.symbol:
                roll.append(
                    [NAMES[p], p, r.date, prev.symbol, r.symbol, changes[r.date, "one"], changes[r.date, "budget"]]
                )
    require(len(roll) == 276, "MISSING_ROLL")
    return dict(trades=rows, rolls=roll)


def checks(ev, timing):
    phase = [
        [
            "品种",
            "口径",
            "固定规则",
            "规则标识",
            "年初是否入选2024",
            "全期描述排序第一",
            "主情景笔数",
            "主净额元",
            "移位组",
            "可移动组",
            "重排次数",
            "重排笔数中位",
            "重排净额中位元",
            "重排净额95%分位元",
            "原值高于重排次数",
            "相同次数",
            "右尾比例",
        ]
    ]
    for p in PRODUCTS:
        for q in SCOPES:
            study = ev["results"][q][p]
            winner = study["trials"]["stage"]["stage"]["key"]
            for k, x in timing[q][p].items():
                phase.append(
                    [
                        NAMES[p],
                        MODE[q],
                        label(k),
                        k,
                        int(k == winner),
                        int(k == study["exploratory"]),
                        x["n"],
                        cash(x["original"]),
                        x["blocks"],
                        x["movable"],
                        x["draws"],
                        x["median_trades"],
                        cash(x["median"]),
                        cash(x["q95"]),
                        x["below"],
                        x["tied"],
                        x["tail"],
                    ]
                )
    return dict(phase=phase)


def review(ev):
    return dict(
        task="ARCH-008",
        screen=ev["summary"],
        model_calls=0,
        order_calls=0,
        no_execution=True,
        activation=[],
        eligible_for_new_observation=[
            (k, p, key)
            for k in SCOPES
            for p in PRODUCTS
            for key, t in ev["results"][k][p]["trials"].items()
            if t.get("gate", {}).get("strong")
        ],
        independent_review="PENDING",
        source="2021-01-04 to 2026-12-21, reused history",
    )


def export(check=False):
    ev = read(EVALUATION)
    studies = get_studies()
    tables = {**totals(ev), **decisions(ev, studies), **checks(ev, read(TIMING)), **trades(ev)}
    publish(HERE / "review.json", review(ev), check)
    for name, rows in tables.items():
        publish(HERE / f"{name}.csv", csvbytes(rows), check)
    print({k: len(v) - 1 for k, v in tables.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    export(parser.parse_args().check)
