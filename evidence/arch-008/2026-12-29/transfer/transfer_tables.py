"""Human-readable evidence for the frozen panel and all matched counterfactuals."""

from __future__ import annotations

import argparse
from collections import defaultdict
from transfer_rules import NAMES, CU, HERE, read, publish, require, SPECS, SCENARIOS, BOTH, STARTS, build, src
from transfer_labels import meta, NICK, FEATURED, group
from transfer_eval import CASH, RESULT, PAIR
from transfer_misses import OUTPUT as MISS
from transfer_audit import AUDIT
from balance_tables import record
from protect_book import operate
from protect_diagnostics import gap_parts
from protect_tables import basics, tails, changes, limits
from protect_labels import FAIL, FLOW, EXITED, CASES, content, amount as money
from swing_book import stamp


def opening(rows, records):
    for day, r in records.items():
        rows["decisions"].append(
            {
                "交易日": day,
                "合约": r["contract"],
                "确认": "10:00",
                "方向": r["side"],
                "周方向": r["week"],
                "20日方向": r["move20"],
                "方向效率至少30%": int(r["efficient"]),
                "上次可得跳空估计元": money(r["gap"]),
                "可用历史数": r["history"],
                "此前60次估计中位数元": r["median_twice"] / 200 if r["median_twice"] is not None else "",
                "初始保护距离元": money(r["distance"]),
                "计划风险元": money(r["risk"]),
                "通过的条件": " ".join(r["labels"]),
            }
        )


def missed(rows, who, t):
    if not t["rows"]:
        return
    who = {**who, "逐笔范围": "全部" if t["scope"] == "all" else "仅沪铜"}
    worst = min(t["rows"], key=lambda v: v["net"])
    tail = min(t["rows"], key=lambda v: v["tail"])
    rows["miss-summary"].append(
        {
            **who,
            "删一笔重算数": len(t["rows"]),
            "净正": sum(v["net"] > 0 for v in t["rows"]),
            "去最佳年和其余三笔仍为正": sum(v["tail"] > 0 for v in t["rows"]),
            "未超限": sum(v["healthy"] for v in t["rows"]),
            "每年盈利": sum(v["worst_year"] > 0 for v in t["rows"]),
            "最差元": money(worst["net"]),
            "最差删单日期": worst["when"],
            "最差删单品种": NAMES[worst["p"]],
            "最差剔除后元": money(tail["tail"]),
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
                if n in miss[y].get(c, {}):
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
    expected = {"screen": 143, "summary": 572, "paired": 1324, "missed": 5691, "scenarios": 4862, "decisions": 90}
    require(expected.keys() <= rows.keys(), "REQUIRED_TABLES")
    for k, arr in rows.items():
        require(len(arr) == expected.get(k, len(arr)), "ROWS_" + k)
    for k, arr in rows.items():
        publish(HERE / (k + ".csv"), content(arr), check)
    print("Research tables", len(rows), {k: len(v) for k, v in rows.items()})


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
