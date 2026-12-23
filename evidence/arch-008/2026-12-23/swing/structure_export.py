"""Publish all structural follow-ups, with a time-matched and a separately tradable day-only comparison."""

from __future__ import annotations
from collections import Counter
import argparse

from swing_base import HERE, PRODUCTS, NAMES, YEARS, read, publish, require, src
from swing_export import cash, csvbytes
from swing_labels import SCENARIOS, REASONS, reason, level
from swing_book import stamp
from swing_statistics import total_years
from fine_collect import binding
from structure_book import RULES, SOURCE, OUTCOME, ALL_CASES, EXPANDED, assemble, verified, evaluate

CAPTIONS = {**SCENARIOS, "flat": "当日平仓"}


def tickets(p, key, b):
    return [
        [
            NAMES[p],
            p,
            RULES[key],
            key,
            r.month,
            "多" if r.side > 0 else "空",
            b.days[r.begin],
            stamp(r.leg.start_minute),
            b.days[r.end],
            stamp(r.leg.end_minute),
            r.end - r.begin,
            REASONS[r.leg.reason],
            r.leg.gap,
            r.leg.thin,
            *[
                cash(n)
                for n in (
                    r.before,
                    r.cap,
                    r.risk,
                    r.reserved,
                    sum(r.leg.marks),
                    r.priced.fee_in + r.priced.fee_out,
                    r.priced.slip_in + r.priced.slip_out,
                    r.priced.net,
                    r.before + r.priced.net,
                )
            ],
        ]
        for r in b.orders
    ]


def write_rows(p, key, entry):
    m = entry["metrics"]
    f = entry["flow"]
    a = m["base"]
    pair = entry["paired"]
    idcols = [NAMES[p], p, RULES[key], key]
    primary = [
        *idcols,
        *[f.get(k, 0) for k in ("signals", "occupied", "budget", "capital", "band", "empty", "trades")],
        pair.get("crossed", 0),
        a["winrate"],
        a["factor"],
        a["pct"],
        a["dd_pct"],
        a["breach"],
        a["gaps"],
        a["thin"],
        *[cash(a[k]) for k in ("gross", "fee", "slip", "net", "dd", "ex3")],
        *[cash(m[k]["net"]) for k in ("stress", "delay", "combined", "shorter", "longer", "thin", "reverse", "flat")],
        *[
            cash(pair.get(k, 0))
            for k in ("flat_net", "increment", "first_day", "after_first_day", "long_net", "short_net")
        ],
        sum(n > 0 for n in a["annual"].values()),
        cash(total_years(a, 2025)),
        *([cash(b[col]) for col in ("low", "joint") for b in entry["bounds"]] or [""] * 4),
        level(entry),
        reason(entry),
    ]
    detail = []
    for case in ALL_CASES:
        r = m[case]
        detail.append(
            [
                *idcols,
                CAPTIONS[case],
                r["trades"],
                r["long"],
                r["wins"],
                r["overnights"],
                r["breach"],
                r["gaps"],
                r["margin_call"],
                *[cash(r[k]) for k in ("gross", "fee", "slip", "penalty", "net", "dd", "ex3", "worst")],
                *[cash(r["annual"][str(y)]) for y in YEARS],
            ]
        )
    return primary, detail


def report(check=False):
    raw = read(SOURCE)
    require(raw["provenance"] == binding(), "STRUCT_INCONSISTENT")
    table = [
        [
            "品种",
            "代码",
            "规则",
            "标识",
            "所有信号",
            "已持仓或当日退出",
            "超预算",
            "资金不足",
            "跳离区间",
            "无成交量",
            "完成笔数",
            "跨日笔数",
            "胜率%",
            "盈利因子",
            "净收益率%",
            "回撤%",
            "实际亏损超限",
            "跳空",
            "薄量",
            "毛额元",
            "手续费元",
            "滑点元",
            "净额元",
            "日末回撤元",
            "去前三笔元",
            "加压元",
            "延迟元",
            "联合元",
            "三日元",
            "七日元",
            "薄量元",
            "反向元",
            "独立日内元",
            "相同开仓日内元",
            "相同开仓隔夜增量元",
            "入场日净额元",
            "后续日净额元",
            "多头元",
            "空头元",
            "盈利年数",
            "2025年起净额元",
            "10日下界元",
            "20日下界元",
            "10日总校正元",
            "20日总校正元",
            "检验",
            "未通过项目",
        ]
    ]
    cases = [
        [
            "品种",
            "代码",
            "规则",
            "标识",
            "情景",
            "笔数",
            "多单",
            "盈利笔数",
            "跨交易日次数",
            "实际超限",
            "跳空",
            "保证金缺口",
            "毛额元",
            "手续费元",
            "滑点元",
            "薄量扣减元",
            "净额元",
            "日末回撤元",
            "剔除前三笔元",
            "最差一笔元",
            *map(str, YEARS),
        ]
    ]
    receipts = [
        [
            "品种",
            "代码",
            "规则",
            "标识",
            "合约",
            "方向",
            "开仓交易日",
            "开仓时刻",
            "平仓交易日",
            "平仓时刻",
            "跨交易日数",
            "退出",
            "跳空",
            "薄量",
            "入场前权益元",
            "风险上限元",
            "事前风险元",
            "预留资金元",
            "毛额元",
            "手续费元",
            "滑点元",
            "净额元",
            "退出后权益元",
        ]
    ]
    pace = src.Pacer()
    total = Counter()
    results = {}
    for p in PRODUCTS:
        data = verified(p, raw)
        results[p] = {}
        for key in RULES:
            entry, book = evaluate(p, data, key)
            results[p][key] = entry
            primary, details = write_rows(p, key, entry)
            table.append(primary)
            cases.extend(details)
            receipts.extend(tickets(p, key, book))
            a = entry["metrics"]["base"]
            total["tested"] += 1
            total["traded"] += int(a["trades"] > 0)
            total["profitable"] += int(a["net"] > 0)
            total["after_stress"] += int(min(entry["metrics"][k]["net"] for k in ("base", "stress")) > 0)
            total["overnight_improved"] += int(entry["paired"].get("increment", 0) > 0)
            total["positive_without_three"] += int(a["ex3"] > 0)
            total["breaches"] += a["breach"]
            total["signals"] += entry["flow"].get("signals", 0)
            total["tickets"] += a["trades"]
            total["multi_day"] += entry["paired"].get("crossed", 0)
            for k in ("pre", "nominal", "family", "strong"):
                total[k] += int(entry["gate"][k])
            pace.pace()
    require(len(table) == 31 and len(cases) == 301 and len(receipts) - 1 == total["tickets"], "STRUCT_TOTALS")
    for k, rows in [("structure", table), ("structure-cases", cases), ("structure-trades", receipts)]:
        publish(HERE / f"{k}.csv", csvbytes(rows), check)
    publish(OUTCOME, dict(results=results, total=total, joint=EXPANDED, eligible=[], status="EXPLORATORY"), check)
    print(dict(total))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--assemble", action="store_true")
    options = parser.parse_args()
    if options.assemble:
        assemble()
    report(options.check)
