"""Human-readable evidence for the frozen panel and all matched counterfactuals."""

from __future__ import annotations

import argparse
from collections import defaultdict
from balance_rules import NAMES, CU, HERE, read, publish, require, SPECS, SCENARIOS, BOTH, STARTS, build, src
from balance_labels import meta, NICK, FEATURED, group
from balance_eval import CASH, RESULT, PAIR
from balance_misses import OUTPUT as MISS
from balance_diagnostics import AUDIT
from protect_book import operate
from protect_diagnostics import gap_parts, leg_totals
from protect_tables import basics, tails, components, changes, limits
from protect_labels import FAIL, FLOW, EXITED, CASES, content, amount as money
from swing_book import stamp


def opening(rows, records):
    for t in records:
        curve = t["curve"] or {}
        rows["decisions"].append(
            {
                "交易日": t["day"],
                "品种": NAMES[t["p"]],
                "合约": t["contract"],
                "确认": f"{t['cut'] // 60:02d}:{t['cut'] % 60:02d}",
                "方向": "多" if t["side"] > 0 else "空",
                "原规则": t["parent"],
                "研究规则": t["key"],
                "决策": t["decision"],
                "分支": t["branch"],
                "周方向": t["week"],
                "月差符号": curve.get("level"),
                "五日变化符号": curve.get("slope5"),
                "二十日变化符号": curve.get("slope20"),
                "前五日负月差次数": curve.get("neg"),
                "结构距离元": money(t["distance"]),
                "历史跳空缓冲元": money(t["gap"]),
                "原计划风险元": money(t["raw"]),
                "新计划风险元": money(t["effective"]),
            }
        )


def offset(rows, who, info):
    for mode, d in info.items():
        labels = {**who, "核算": "各自独立" if mode == "independent" else "共享资金实际贡献"}
        for when, h, c in d["months_list"]:
            rows["months"].append(
                {
                    **labels,
                    "月份": when,
                    "生猪元": money(h),
                    "棉花元": money(c),
                    "抵补生猪损失元": money(min(max(0, -h), max(0, c))),
                    "共同亏损": int(h < 0 and c < 0),
                }
            )
        for k, unit in [("days", "交易日"), ("months", "月"), ("cotton_loss_months", "月")]:
            t = d[k]
            rows["offset"].append(
                {
                    **labels,
                    "间隔": unit,
                    "观察主体": "棉花" if k == "cotton_loss_months" else "生猪",
                    "总期数": t["n"],
                    "同时有损益": t["both"],
                    "相关": t["corr"],
                    "主体亏损期": t["loss"],
                    "另一品种盈利": t["help"],
                    "无损益": t["neutral"],
                    "共同亏损": t["worse"],
                    "完全覆盖": t["fully"],
                    "主体负期合计元": money(t["initial"]),
                    "对应另一品种合计元": money(t["change"]),
                    "最多抵补实际亏损元": money(t["covered"]),
                    "同期加重损失元": money(t["aggravated"]),
                    "生猪最大回撤首日": d["peak_after"],
                    "生猪最低点": d["low"],
                    "生猪回撤元": money(d["draw"]),
                    "回撤时棉花合计元": money(d["during"]),
                }
            )


def missed(rows, who, t):
    worst = t["rows"][t["worst"]]
    tail = t["rows"][t["tail_worst"]]
    rows["miss-summary"].append(
        {
            **who,
            "删一笔重算数": len(t["rows"]),
            "净正": t["positive"],
            "去最佳年和其余三笔仍为正": t["positive_tail"],
            "未超限": t["no_over"],
            "每年盈利": t["all_years"],
            "最差元": money(t["worst_net"]),
            "最差删单日期": worst["when"],
            "最差删单品种": NAMES[worst["p"]],
            "最差剔除后元": money(t["worst_tail"]),
            "最差剔除删单日": tail["when"],
            "最差剔除删单品种": NAMES[tail["p"]],
        }
    )
    for i, q in enumerate(t["rows"], 1):
        rows["missed"].append(
            {
                **who,
                "序号": i,
                "交易日": q["when"],
                "品种": NAMES[q["p"]],
                "合约": q["month"],
                "漏开": stamp(q["entry"]),
                "原本退出": stamp(q["exit"]),
                "原本净额元": money(q["original"]),
                "重算成交": q["trades"],
                "重算净额元": money(q["net"]),
                "变化元": money(q["difference"]),
                "重算回撤元": money(q["drawdown"]),
                "重算最差年元": money(q["worst_year"]),
                "去最佳年与其余三笔元": money(q["tail"]),
                "未超限": int(q["healthy"]),
            }
        )


def skipped(rows, who, t):
    v = t["delivery"]
    rows["omissions"].append(
        {
            **who,
            "有信号日": t["signals"],
            "十组均衡错过最差元": money(t["minimum"]),
            "十组最佳元": money(t["maximum"]),
            "净正组": t["profitable"],
            "净正且未超限组": t["clean"],
            "全年均盈利组": t["all_years"],
            "十组中最差年元": money(min(t["minimum_annual"].values())),
            "逐年去最好一笔静态元": money(t["static"]),
            "删对应当日品种重算元": money(t["replayed"]["net"]),
            "去年度": v["best"],
            "再去合约": " ".join(v["dropped"]),
            "剩余元": money(v["net"]),
        }
    )
    for q in [*t["trials"], t["replayed"]]:
        rows["skip-detail"].append(
            {
                **who,
                "每十日去除序号从零起": q.get("offset", "各年最佳对应品种"),
                "移除日数": q.get("removed", len(t["removed"])),
                "重算成交": q["trades"],
                "净额元": money(q["net"]),
                "回撤元": money(q["drawdown"]),
                "最差年元": money(min(q["annual"].values())),
                "单笔超限": q["breaches"],
                "合计超限": q["cohorts"],
            }
        )


def record(rows, ident, y, c, m, bounds, a, j):
    who = {**ident, "起点": y, "成本": CASES[c]}
    rows["summary"].append(
        {
            **who,
            **basics(m),
            **tails(m),
            **limits(bounds),
            "最深回撤前高日": j["peak"],
            "回撤谷底": j["bottom"],
            "最长水下交易日": j["duration"],
            "最长水下首日": j["since"],
            "重返高位日": j["return_to_high"],
            "亏损窗口": j["losing"],
            "持平窗口": j["zero"],
        }
    )
    rows["attribution"].append({**who, **components(a["overall"])})
    for yr, net in sorted(m["annual"].items()):
        z = a["annual"].get(yr, leg_totals([]))
        require(z["net"] == net, "EXPORTED_YEAR")
        rows["annual"].append({**who, "年度": yr, **components(z)})
    for k, t in a["components"].items():
        rows["components"].append({**who, "品种": NAMES[k], **components(t)})
    for k, t in a["without"].items():
        rows["without"].append(
            {
                **who,
                "删去": NAMES[k],
                "原净额元": money(m["net"]),
                "原回撤元": money(m["dd"]),
                "直接贡献元": money(t["contribution"]),
                "删后替代交易影响元": money(t["substitution"]),
                "保留该品种实际增益元": money(t["actual"]),
                "删后净额元": money(t["net"]),
                "删后回撤元": money(t["dd"]),
                "删后再去最佳年及其余三笔元": money(t["tail"]),
                "删后未超限": int(t["healthy"]),
                **changes(t["bridge"]),
            }
        )
    rows["fees"].append(
        {
            **who,
            "原净额元": money(m["net"]),
            "分段费用重算元": money(a["tariff"]["net"]),
            "分段最大回撤元": money(a["tariff"]["dd"]),
            "分段超限": a["tariff"]["breach"],
            "固定成交每边另加一跳元": money(a["overall"]["extra_tick_net"]),
            **changes(a["tariff"]),
        }
    )
    offset(rows, who, a["pair"])
    if "omit" in a:
        skipped(rows, who, a["omit"])


def tables(rows, results, cash, audit, miss, pairs):
    for n, spec in SPECS.items():
        ident = {"范围": NICK[group(spec)], "账户": n}
        stats = results["accounts"][n]
        g = stats["gate"]
        b, m = stats["metrics"]["base"], stats["metrics"]["stress"]
        z = stats["recent"]["stress"]
        rows["screen"].append(
            {
                **meta(n),
                "主展示": int(FEATURED[group(spec)] == n),
                **basics(b),
                **tails(b),
                "加压元": money(m["net"]),
                "加压回撤元": money(m["dd"]),
                "加压去最佳年与其余三笔元": money(m["after_both"]),
                "重启加压元": money(z["net"]),
                "重启加压去最佳年与其余三笔元": money(z["after_both"]),
                "成本执行及集中度通过": int(g["cost_and_tail"]),
                "全部通过": int(g["full"]),
                "未过项目": "、".join(FAIL[k] for k in g["failed"]),
            }
        )
        for yr in STARTS:
            y = str(yr)
            metrics = stats["metrics" if yr == 2021 else "recent"]
            for c in BOTH:
                bounds = stats["bounds" if yr == 2021 else "recent_bounds"][c]
                record(rows, ident, y, c, metrics[c], bounds, audit[y][c][n], cash[y]["daily"][n][c]["journey"])
                if n in miss[y][c]:
                    missed(rows, {**ident, "起点": y, "成本": CASES[c]}, miss[y][c][n])
            for k in SCENARIOS:
                z = metrics[k]
                rows["scenarios"].append({**ident, "起点": y, "情景": CASES[k], **basics(z), **tails(z)})
    for y, comparisons in pairs.items():
        for v in comparisons.values():
            for c in BOTH:
                z = v[c]
                rows["paired"].append(
                    {
                        "起点": y,
                        "成本": CASES[c],
                        "问题": v["question"],
                        "原账户": v["from"],
                        "新账户": v["to"],
                        "净变化元": money(z["delta"]),
                        "毛变化元": money(z["gross"]),
                        "手续费滑点变化元": money(z["costs"]),
                        "成交变化": z["trades"],
                        "回撤变化元": money(z["dd"]),
                        "剔除最佳年差额元": money(z["after_year"]),
                        "剔除最大三个入场日增益元": money(z["ex3"]),
                        **limits(z["bounds"]),
                        **changes(z["change"]),
                    }
                )


def journal(rows, x, results, pace):
    for n, spec in SPECS.items():
        ident = {"范围": NICK[group(spec)], "账户": n}
        logs = []
        b = operate(x, spec, "base", journal=logs)
        require(b.metric["net"] == results["accounts"][n]["metrics"]["base"]["net"], "EXPORT_CASH")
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
                    "额外跳空预留元": money(e.get("buffer", 0)),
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
            if q == CU:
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


def evaluate(check=False):
    x, decisions = build()
    rows = defaultdict(list)
    results = read(RESULT)
    opening(rows, decisions)
    tables(rows, results, read(CASH), read(AUDIT), read(MISS), read(PAIR))
    journal(rows, x, results, src.Pacer())
    expected = {"screen": 99, "summary": 396, "paired": 736, "missed": 23182, "scenarios": 3366, "decisions": 1273}
    for k, arr in rows.items():
        require(len(arr) == expected.get(k, len(arr)), "ROWS_" + k)
    for k, arr in rows.items():
        publish(HERE / (k + ".csv"), content(arr), check)
    print("Research tables", len(rows), {k: len(v) for k, v in rows.items()})


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
