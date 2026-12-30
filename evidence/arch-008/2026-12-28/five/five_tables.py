"""Readable, fen-reconciled accounting, counterfactuals and rejection reasons for all five markets."""

from __future__ import annotations

import argparse
from collections import defaultdict, Counter

from five_rules import HERE, PRODUCTS, IDEAS, NAMES, PP, CU, TIERS, YEARS, CASES, src, read, publish, require
from five_source import INDEX
from five_book import accounts, operate, panel, policy, verified_history, measure
from five_train import frozen
from five_eval import RESULT, BOTH, FAMILY, PAIR_FAMILY
from five_diagnostics import OUTPUT
from five_labels import MARKETS, FAIL, FLOW, CASES as MODES, EXITED, title, meta, amount as yuan, low, filtered, content
from swing_book import stamp


def totals(m):
    return {
        "成交": m["trades"],
        "赢单": m["wins"],
        "胜率%": m["winrate"],
        "毛额元": yuan(m["gross"]),
        "手续费元": yuan(m["fee"]),
        "滑点元": yuan(m["slip"]),
        "额外扣减元": yuan(m["penalty"]),
        "净额元": yuan(m["net"]),
        "累计收益%": m["pct"],
        "最大日末回撤元": yuan(m["dd"]),
        "最差单元": yuan(m["worst"]),
        "亏损超预算": m["breach"],
        "开盘越过止损": m["gaps"],
        "去三笔元": yuan(m["ex3"]),
    }


def bounds(v):
    return {
        k: yuan(low(v, key))
        for k, key in zip(
            ("单项最低下界元", "组内最低下界元", "五千次比较最低下界元"), ("low", "corrected", "joint"), strict=True
        )
    }


def blocks(rows, who, name, cost, group, vals):
    for s in vals:
        rows["blocks"].append(
            {
                "对象": who,
                "序列": name,
                "成本": MODES[cost],
                "组内比较数": group,
                "区块天数": s["width"],
                "抽样数": s["draws"],
                "非正次数": s["below"],
                **bounds([s]),
            }
        )


def emit_results(rows, p, tag, item, diag):
    ref = meta(p, tag)
    a, s = (item["metrics"][c] for c in BOTH)
    g = item["gate"]
    rows["summary"].append(
        {
            **ref,
            "起始": a["first"],
            "信号": a["flow"].get("signals", 0),
            **{v: a["flow"].get(k, 0) for k, v in FLOW.items() if k != "trades"},
            **totals(a),
            "加压净额元": yuan(s["net"]),
            "加压去三笔元": yuan(s["ex3"]),
            "去最好年元": yuan(a["after_year"]),
            "去最好年再去三笔元": yuan(a["after_both"]),
            "加压同剔元": yuan(s["after_both"]),
            "2023起元": yuan(item["recent"]["base"]["net"]),
            "2023起加压元": yuan(item["recent"]["stress"]["net"]),
            **bounds(item["bounds"]["base"]),
            "盈利年份": sum(v > 0 for v in a["annual"].values()),
            "经济条件": int(g["economic"]),
            "经济执行及集中度": int(g["strict_economic"]),
            "完整通过": int(g["full"]),
            "未过原因": "、".join(FAIL[r] for r in g["failed"]),
        }
    )
    for c in CASES:
        m = item["metrics"][c]
        require(m["gross"] - m["fee"] - m["slip"] - m["penalty"] == m["net"], "REPRICE")
        rows["cases"].append(
            {
                **ref,
                "情景": MODES[c],
                **totals(m),
                "隔夜数": m["overnights"],
                "资金不足": m["margin_call"],
                "超额放行": m["over_cap"],
            }
        )
    for c in BOTH:
        m = item["metrics"][c]
        r = item["recent"][c]
        h = {**ref, "成本": MODES[c]}
        rows["recent"].append(
            {**h, **totals(r), "去最好年元": yuan(r["after_year"]), "同时剔除元": yuan(r["after_both"])}
        )
        for y, v in m["annual"].items():
            rows["annual"].append(
                {
                    **h,
                    "年份": y,
                    "成交": m["counts"][y],
                    "上半年元": yuan(m["halves"][y + "H1"]),
                    "下半年元": yuan(m["halves"][y + "H2"]),
                    "净额元": yuan(v),
                }
            )
        w = m["rolling"]
        rows["windows"].append(
            {
                **h,
                "连续252交易日窗口": w["count"],
                "盈利窗口": w["positive"],
                "最弱元": yuan(w["weakest"]),
                "开始": w["start"],
                "结束": w["end"],
                "去最好季度元": yuan(w["exq"]),
                "去最好年元": yuan(m["after_year"]),
                "去最好年再去三笔元": yuan(m["after_both"]),
            }
        )
        blocks(rows, MARKETS[p], tag, c, FAMILY, item["bounds"][c])
        q = diag[c]
        d = q["delivery"]
        t = d["resimulated"]
        rows["delivery"].append(
            {
                **h,
                "去掉年份": d["year"],
                "再去掉合约": "、".join(sorted(d["removed"])),
                "直接扣除元": yuan(d["direct"]),
                "重算成交": t["trades"],
                "重算净额元": yuan(t["net"]),
                "超预算": t["breach"],
            }
        )
        for lag, n in q.get("minute", {}).items():
            rows["timing"].append(
                {
                    **h,
                    "额外延后分钟": lag,
                    "原净额元": yuan(m["net"]),
                    "重算成交": n["trades"],
                    "重算净额元": yuan(n["net"]),
                    "去三笔元": yuan(n["ex3"]),
                    "回撤元": yuan(n["dd"]),
                    "超预算": n["breach"],
                }
            )
        if "dated" in q:
            a = q["dated"]
            rows["fees"].append(
                {
                    **h,
                    "原净额元": yuan(a["original"]),
                    "分段费用重算元": yuan(a["altered"]),
                    "变化元": yuan(a["delta"]),
                    "新成交": a["trades"],
                    "去三笔元": yuan(a["ex3"]),
                    "回撤元": yuan(a["dd"]),
                    "超预算": a["breaches"],
                }
            )


def emit_paired(rows, p, comparisons):
    for key, measurements in comparisons.items():
        u, v = key.split("_")
        for c, z in measurements.items():
            blocks(rows, MARKETS[p], key, c, PAIR_FAMILY, z["bounds"])
            rows["pairs"].append(
                {
                    "品种": NAMES[p],
                    "原规则": u,
                    "新规则": v,
                    "预算": f"{TIERS[p] / 10000:.2f}%",
                    "成本": MODES[c],
                    "成交变化": z["trades"],
                    "毛额变化元": yuan(z["gross"]),
                    "成本变化元": yuan(z["costs"]),
                    "净变化元": yuan(z["delta"]),
                    "回撤变化元": yuan(z["dd"]),
                    "去三项变化元": yuan(z["ex3"]),
                    "去最佳年变化元": yuan(z["after_year"]),
                    **{str(y) + "增量元": yuan(z["annual"][str(y)]) for y in YEARS},
                    **{
                        t: z["counts"].get(k, 0)
                        for k, t in zip(
                            ("same", "retimed", "opposite", "repriced", "lost", "added"),
                            ("相同", "改时间", "改方向", "改退出或金额", "取消", "新增"),
                            strict=True,
                        )
                    },
                    **bounds(z["bounds"]),
                }
            )


def emit_compare(rows, decisions, diagnostics):
    for p in PRODUCTS:
        for y, v in decisions.items():
            info = v["choices"][p]
            k = info["key"]
            rows["choices"].append(
                {
                    "品种": NAMES[p],
                    "年份": y,
                    "训练截止": v["through"],
                    "训练日数": v["days"],
                    "规则编号": k,
                    "选择": title(p, k) if k else "空仓",
                    "合格数": info["eligible"],
                    "合格排序": "、".join(info["order"]),
                }
            )
        for c, comp in diagnostics["annual"][p].items():
            a, w = comp["locked"], comp["annual"]
            rows["lock"].append(
                {
                    "品种": NAMES[p],
                    "成本": MODES[c],
                    "2024规则": comp["key"] or "空仓",
                    "固定至末日元": yuan(a["net"]),
                    "重选至末日元": yuan(w["net"]),
                    "重选净变化元": yuan(w["net"] - a["net"]),
                    "固定超预算": a["breach"],
                    "重选超预算": w["breach"],
                }
            )
    for k, v in diagnostics["limits"].items():
        for c, r in v.items():
            rows["pp-budget"].append(
                {
                    "代码": k,
                    "规则": title(PP, k),
                    "成本": MODES[c],
                    "0.15%笔数": r["smaller"],
                    "0.50%笔数": r["larger"],
                    "完全重合": r["same"],
                    "仅高档元": yuan(r["extra"]),
                    "仅低档元": yuan(r["missed"]),
                    "提高后净变化元": yuan(r["delta"]),
                    "回撤变化元": yuan(r["dd_change"]),
                }
            )
    for k, v in diagnostics["copper"].items():
        for c, r in v.items():
            h = {"原规则": IDEAS[CU][k][1], "对照": k, "规则": title(CU, k), "成本": MODES[c]}
            n, val = r["counts"], r["net"]
            rows["cu-risk"].append(
                {
                    **h,
                    "对齐成交": n.get("matched", 0),
                    "拦截": n.get("blocked", 0),
                    "原超预算": n.get("original_over", 0),
                    "其中拦截": n.get("refused", 0),
                    "保留并修复": n.get("prevented", 0),
                    "沿用仍超预算": n.get("retained", 0),
                    "对齐成交超预算": n.get("breach", 0),
                    "对齐原净额元": yuan(val.get("anchor", 0)),
                    "对齐新净额元": yuan(val.get("alternate", 0)),
                    "被拦截原净额元": yuan(val.get("blocked", 0)),
                }
            )
            for a in r["overruns"]:
                rows["cu-loss"].append(
                    {
                        **h,
                        "交易日": a["day"],
                        "合约": a["month"],
                        "预算元": yuan(a["cap"]),
                        "原净额元": yuan(a["original"]),
                        "对照净额元": yuan(a["alternate"]),
                        "结果": {**EXITED, **FLOW}[a["reason"]],
                    }
                )


def hhmm(minutes):
    return f"{minutes // 60:02}:{minutes % 60:02}"


def replay(x, rule, case, ref):
    journal = []
    b = operate(x, rule, case, journal=journal)
    require(
        measure(b, True) == ref
        and Counter(r[3] for r in journal) == Counter({k: v for k, v in b.flow.items() if k != "signals"}),
        "FLOW_LEDGER",
    )
    return b, journal


def emit_trading(rows, x, p, tag, rule, ref):
    for c in BOTH:
        b, journal = replay(x, rule, c, ref["metrics"][c])
        if c == "base":
            for d, m, k, status, cap, e in journal:
                rows["signals"].append(
                    {
                        "研究组": MARKETS[p],
                        "账户": tag,
                        "品种": NAMES[m],
                        "日期": d,
                        "信号时刻": hhmm(e["cut"]),
                        "合约": e["months"][0],
                        "规则": k,
                        "分支": e["branch"],
                        "方向": "多" if e["side"] > 0 else "空",
                        "止损距离元": yuan(e["distance"]),
                        "跳空预留元": yuan(e["buffer"]),
                        "计划风险元": yuan(e["risk"]),
                        "预算元": yuan(cap) if cap else "",
                        "结果": FLOW[status],
                    }
                )
        for t in b.orders:
            leg = t.leg
            px = t.priced
            qty = px.fee_in + px.fee_out + px.slip_in + px.slip_out
            require(px.penalty == 0 and px.net + qty == sum(sum(v) for v in leg.marks), "TRADE_COST")
            rows["trades"].append(
                {
                    "研究组": MARKETS[p],
                    "账户": tag,
                    "成本": MODES[c],
                    "品种": NAMES[t.products[0]],
                    "规则": t.key,
                    "合约": t.months[0],
                    "方向": "多" if t.side > 0 else "空",
                    "开仓": stamp(leg.start),
                    "退出": stamp(leg.end),
                    "退出交易日": leg.through,
                    "退出原因": EXITED[leg.reason],
                    "开仓前元": yuan(t.before),
                    "预算元": yuan(t.cap),
                    "计划风险元": yuan(t.risk),
                    "资金预留元": yuan(t.reserve),
                    "毛额元": yuan(px.net + qty),
                    "开仓手续费元": yuan(px.fee_in),
                    "平仓手续费元": yuan(px.fee_out),
                    "开仓滑点元": yuan(px.slip_in),
                    "平仓滑点元": yuan(px.slip_out),
                    "净额元": yuan(px.net),
                    "超过预算元": yuan(max(0, -px.net - t.cap)),
                    "开盘越过止损": int(bool(leg.gap)),
                }
            )


def build():
    rows = defaultdict(list)
    z = read(RESULT)
    u = read(OUTPUT)
    choices = frozen()
    x = panel(verified_history())
    pace = src.Pacer()
    for p, tag in accounts():
        item = z["accounts"][p][tag]
        emit_results(rows, p, tag, item, u["checks"][p][tag])
        emit_trading(rows, x, p, tag, policy(p, tag, choices), item)
        pace.pace()
    for p in PRODUCTS:
        emit_paired(rows, p, z["contrasts"][p])
    emit_compare(rows, choices, u)
    counts = read(INDEX)["coverage"]
    rows["rolls"] = filtered("rolls")
    rows["coverage"] = filtered("coverage")
    for row in rows["coverage"]:
        c = counts[row["代码"]]
        require(int(row["主力日数"]) == c["main_days"] and int(row["可判断日"]) == c["ready"], "DAYS")
        row["独立计划数"] = c["decisions"]
    require(
        len(rows["summary"]) * 2 == FAMILY
        and len(rows["pairs"]) == PAIR_FAMILY
        and len(rows["cases"]) == z["statistics"]["books"]
        and len(rows["coverage"]) == len(PRODUCTS),
        "TABLE_GRID",
    )
    return rows


def run(check=False, preview=False):
    from five_rules import RUNTIME

    root = RUNTIME / "tables" if preview else HERE
    tabs = build()
    for name, records in tabs.items():
        publish(root / (name + ".csv"), content(records), check)
    print("Tables", len(tabs), {k: len(tabs[k]) for k in ("summary", "pairs", "signals", "trades")})


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--preview", action="store_true")
    args = ap.parse_args()
    run(args.check, args.preview)
