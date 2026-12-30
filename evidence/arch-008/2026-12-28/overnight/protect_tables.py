"""Readable cash audits. All calculation takes place before conversion from fen to yuan."""

from __future__ import annotations

import argparse
from collections import defaultdict
from protect_rules import CU, NAMES, PREV, HERE, read, require, publish, src
from protect_book import SPECS, SCENARIOS, operate, panel, featured
from protect_source import INDEX
from protect_eval import RESULT, BOTH, STARTS
from protect_diagnostics import OUTPUT, gap_parts, leg_totals
from protect_labels import CASES, FAIL, EXITED, FLOW, LABELS, overview, meta, low, amount as money, content, table
from swing_book import stamp


def basics(m):
    return {
        "成交": m["trades"],
        "赢单": m["wins"],
        "胜率%": m["winrate"],
        "盈利因子": m["factor"],
        "毛额元": money(m["gross"]),
        "手续费元": money(m["fee"]),
        "滑点元": money(m["slip"]),
        "薄量额外扣减元": money(m["penalty"]),
        "净额元": money(m["net"]),
        "累计收益%": m["pct"],
        "最大日末回撤元": money(m["dd"]),
        "回撤%": m["dd_pct"],
        "最差单元": money(m["worst"]),
        "跳过止损": m["gaps"],
        "亏损超预算": m["breach"],
        "合计超预算": m["cohort_over"],
        "同时持仓日": m["concurrent_dates"],
        "最大同时手数": m["peak_slots"],
        "最高计划风险元": money(m["peak_risk"]),
        "合计保证金保守上界元": money(m["peak_margin_bound"]),
        "保证金不足日": m["margin_days"],
    }


def limits(bounds):
    return {
        k: money(low(bounds, j))
        for k, j in zip(["单项下界元", "组内下界元", "扩大比较下界元"], ["low", "corrected", "joint"], strict=True)
    }


def tails(m):
    r = m["rolling"]
    return {
        "盈利年份": sum(v > 0 for v in m["annual"].values()),
        "最佳年": m["best_year"],
        "去最好年元": money(m["after_year"]),
        "去三笔元": money(m["ex3"]),
        "先去年再去三笔元": money(m["after_both"]),
        "盈利252日窗口": r["positive"],
        "全部窗口": r["count"],
        "最差窗口开始": r["start"],
        "最差窗口结束": r["end"],
        "最差窗口净额元": money(r["weakest"]),
    }


def components(t):
    return {
        "成交": t["trades"],
        "空单": t["short"],
        "止盈": t["target"],
        "止损": t["stopped"],
        "跨日笔数": t["carried"],
        "跨日次数": t["overnights"],
        "跨日原始开盘变化元": money(t["raw"]),
        "计入的跨日毛额元": money(t["jump"]),
        "其他毛额元": money(t["other"]),
        "最差跨日开盘元": money(t["worst"]),
        "跨日越过止损": t["gap_stops"],
        "跨日跳过止损多亏元": money(t["over"]),
        "盘中越过止损": t["intraday_stops"],
        "单笔超预算": t["breach"],
        "超过计划风险": t["loss_over_plan"],
        "手续费元": money(t["fees"]),
        "滑点元": money(t["slip"]),
        "净额元": money(t["net"]),
        "多头元": money(t["net"] - t["short_net"]),
        "空头元": money(t["short_net"]),
        "每笔净额元": money(t["net"] / t["trades"]) if t["trades"] else "",
        "每边再加一跳元": money(t["extra_tick_net"]),
        "每边可再承受跳数": round(t["net"] / t["ticks"], 4) if t["ticks"] else "",
    }


def changes(r):
    return {
        "相同入场": r["shared"],
        "完全一致": r["identical"],
        "相同入场的净变化元": money(r["repriced"]),
        "新增": r["added"],
        "新增净额元": money(r["extra"]),
        "失去": r["dropped"],
        "原有未成交部分净额元": money(r["lost"]),
        "合计变化元": money(r["delta"]),
    }


def record(rows, p, n, y, c, m, vals, a):
    who = {**meta(p, n), "起点": y, "成本": CASES[c]}
    rows["summary"].append({**who, **basics(m), **tails(m), **limits(vals)})
    for t in vals:
        rows["blocks"].append({**who, "区块日": t["width"], "次数": t["draws"], "非正次数": t["below"], **limits([t])})
    rows["attribution"].append({**who, **components(a["overall"])})
    for year, net in sorted(m["annual"].items()):
        z = a["annual"].get(year, leg_totals([]))
        require(z["net"] == net, "EXPORT_YEAR")
        rows["annual"].append({**who, "年度": year, **components(z)})
    for k, data in a.get("components", {}).items():
        rows["components"].append({**who, "成员": NAMES[k], **components(data)})
    for k, z in a["without"].items():
        rows["without"].append(
            {
                **who,
                "删去": NAMES[k],
                "原净额元": money(m["net"]),
                "该品种净贡献元": money(z["contribution"]),
                "替代交易净影响元": money(z["substitution"]),
                "重算净额元": money(z["net"]),
                "重算回撤元": money(z["dd"]),
                "重算先去年再去三笔元": money(z["tail"]),
                "单笔超限": z["excess"],
                "合计超限": z["cohort"],
                **changes(z["matches"]),
            }
        )
    for k, z in a["same_entries"].items():
        rows["fixed-entry"].append(
            {
                **who,
                "替代退出规则": k,
                "固定原入场": z["trades"],
                "原净额元": money(z["anchor"]),
                "改退出净额元": money(z["alternate"]),
                "净变化元": money(z["change"]),
                "变好": z["improved"],
                "变差": z["worse"],
                "提早": z["reduced"],
                "延长": z["longer"],
                "止盈": z["target"],
                "含本应拦截": z["denied"],
                "本应拦截净额元": money(z["denied_net"]),
            }
        )
    for k, z in a["challenge"].items():
        rows["entry-checks"].append({**who, "情景": CASES[k], "原净额元": money(m["net"]), **changes(z)})
    if "higher_limit" in a:
        rows["pp-budget"].append({**who, "放宽至": "0.50%", **changes(a["higher_limit"])})
    rows["fees"].append(
        {**who, "原净额元": money(m["net"]), "分段手续费重算元": money(a["tariff"]["net"]), **changes(a["tariff"])}
    )


def scorecards(rows, results, audit):
    for p, n in SPECS:
        v = results["accounts"][p][n]
        g = v["gate"]
        m, s = v["metrics"]["base"], v["metrics"]["stress"]
        rows["screen"].append(
            {
                **meta(p, n),
                "预设主方案": int(n == featured(p)),
                **basics(m),
                **tails(m),
                "加压元": money(s["net"]),
                "加压去最好年再去三笔元": money(s["after_both"]),
                "重启加压元": money(v["recent"]["stress"]["net"]),
                "重启加压先去年再去三笔元": money(v["recent"]["stress"]["after_both"]),
                "旧经济执行与集中度": int(g["strict_economic"]),
                "含新增成交与重启尾部": int(g["cost_and_tail"]),
                "全部通过": int(g["full"]),
                "未过项目": "、".join(FAIL[k] for k in g["failed"]),
            }
        )
        for y in STARTS:
            stats = v["metrics" if y == 2021 else "recent"]
            for c in BOTH:
                bounds = v["bounds" if y == 2021 else "recent_bounds"][c]
                record(rows, p, n, y, c, stats[c], bounds, audit[str(y)][p][n][c])
            for c in SCENARIOS:
                z = stats[c]
                rows["scenarios"].append({**meta(p, n), "起点": y, "情景": CASES[c], **basics(z)})
    for start, all_pairs in results["contrasts"].items():
        for p, items in all_pairs.items():
            for key, entry in items.items():
                orig, alt = key.split("_")
                for c, m in entry.items():
                    rows["paired"].append(
                        {
                            "品种": LABELS[p],
                            "起点": start,
                            "成本": CASES[c],
                            "原方案": orig,
                            "对照": alt,
                            "净变化元": money(m["delta"]),
                            "毛变化元": money(m["gross"]),
                            "费用和滑点变化元": money(m["costs"]),
                            "成交变化": m["trades"],
                            "回撤变化元": money(m["dd"]),
                            "剔除最佳年差额元": money(m["after_year"]),
                            "去最大三个入场日增益元": money(m["ex3"]),
                            **limits(m["bounds"]),
                        }
                    )


def journal(rows, x, results, pace):
    for (p, n), spec in SPECS.items():
        ident = {"范围": LABELS[p], "账户": n}
        logs = []
        b = operate(x, spec, "base", journal=logs)
        require(b.metric["net"] == results["accounts"][p][n]["metrics"]["base"]["net"], "EXPORT_CASH")
        for day, q, k, status, cap, e in logs:
            rows["signals"].append(
                {
                    **ident,
                    "日期": day,
                    "品种": NAMES[q],
                    "合约": e["months"][0],
                    "规则": k,
                    "方向": "多" if e["side"] == 1 else "空",
                    "确认": f"{e['cut'] // 60:02d}:{e['cut'] % 60:02d}",
                    "处理": FLOW[status],
                    "单笔限额元": money(cap),
                    "计划风险元": money(e["risk"]),
                    "保护距离元": money(e["distance"]),
                    "价带预留元": money(e["entry_band"]),
                    "加压摩擦成本元": money(e["friction"]),
                    "预留资金元": money(e["reserve"]),
                }
            )
        for j, t in enumerate(b.orders, 1):
            q = t.products[0]
            detail = {
                **ident,
                "序号": j,
                "品种": NAMES[q],
                "合约": t.months[0],
                "规则": t.key,
                "方向": "多" if t.side == 1 else "空",
            }
            leg = t.leg
            u = t.priced
            pieces = gap_parts(t)
            rows["trades"].append(
                {
                    **detail,
                    "开仓": stamp(leg.start),
                    "平仓": stamp(leg.end),
                    "平仓交易日": leg.through,
                    "退出": EXITED[leg.reason],
                    "前日末权益元": money(t.before),
                    "限额元": money(t.cap),
                    "计划风险元": money(t.risk),
                    "实际初始距离元": money(leg.r),
                    "止盈距离元": money(leg.reward),
                    "开费元": money(u.fee_in),
                    "平费元": money(u.fee_out),
                    "开滑点元": money(u.slip_in),
                    "平滑点元": money(u.slip_out),
                    "净额元": money(u.net),
                    "跨日毛额元": money(sum(v["booked"] for v in pieces)),
                    "跳过止损": leg.gap,
                    "同根双触": leg.tie,
                }
            )
            if p == CU:
                e = x.signals[q][t.begin][t.key]
                for z in pieces:
                    rows["cu-gaps"].append(
                        {
                            **detail,
                            "交易日": b.days[t.begin + z["day"]],
                            "实际开盘": stamp(z["time"]),
                            "跨日开盘变化元": money(z["opening"]),
                            "前收距止损元": money(z["room"]),
                            "越过止损元": money(z["over"]),
                            "入场前跳空估计元": money(e["gap95"]),
                            "整笔净额元": money(u.net),
                        }
                    )
                for instant, gain, action, *room in getattr(leg, "checks", []):
                    rows["cu-decisions"].append(
                        {
                            **detail,
                            "截止": stamp(instant),
                            "账面毛额元": money(gain),
                            "当时距止损元": money(room[0]) if room else "",
                            "预估成本元": money(e["friction"]),
                            "跳空估计元": money(e["gap95"]),
                            "初始距离元": money(leg.r),
                            "当时判断": EXITED[action] if action else "允许持有",
                            "实际退出": stamp(leg.end),
                            "退出原因": EXITED[leg.reason],
                        }
                    )
        pace.pace()


def run(check=False):
    ref = read(INDEX)
    x = panel()
    rows = defaultdict(list)
    results = read(RESULT)
    scorecards(rows, results, read(OUTPUT))
    journal(rows, x, results, src.Pacer())
    f = overview()
    for v in table(PREV / "coverage.csv"):
        p = v["代码"]
        c = ref["coverage"][p]
        require(int(v["可判断日"]) == c["ready"] and int(v["换月次数"]) == len(f[p]["rolls"]), "REPORT_COVERAGE")
        v["独立计划数"] = c["decisions"]
        rows["coverage"].append({**v, "对照信号": ref["controls"][p]})
        for d, u, w, a, b in f[p]["rolls"]:
            rows["rolls"].append({"品种": NAMES[p], "交易日": d, "旧主力": u, "新主力": w, "旧后月": a, "新后月": b})
    for key, record_list in rows.items():
        publish(HERE / (key + ".csv"), content(record_list), check)
    print("CSV", len(rows), {k: len(v) for k, v in rows.items()}, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
