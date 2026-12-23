"""Three read-only weekly views over the committed account paths. No provider requests."""

from __future__ import annotations

import csv
from collections import Counter
from io import StringIO
from cashbook import operate
from entry_diagnostics import retry
from market_scope import require, prior
import retry_watch
import weekly_series

PP = "DCE.pp/band"
CORN = "DCE.c/retake"
FUEL = "SHFE.fu/fu_pp"
NAMES = {PP: "聚丙烯区间回摆", CORN: "玉米周区间收复", FUEL: "燃料油相对聚丙烯（原价带重试）"}
CELLS = ("days", "opened", "closed", "wins", "retried", "fee", "slip", "net", "breach", "realized", "original")
CASES = ("base", "stress")
REASONS = dict(
    signals="信号",
    occupied_signals="持仓跳过信号",
    occupied="占仓日",
    unavailable="条件不可用",
    idle="空仓无信号",
    budget="预算拦截",
    capital="保证金不足",
    band="价格越界",
    empty="无量",
    retries="发起重试",
)


def attribution(why, event, held, cash, fuel):
    # The exit date is still occupied, even if its final mark releases the cash early.
    if event:
        why["signals"] += 1
    if held:
        why["occupied"] += 1
        why["occupied_signals"] += int(bool(event))
    elif not event:
        why["unavailable" if event is None else "idle"] += 1
    elif event["risk"] > prior.limit(cash):
        why["budget"] += 1
    elif event["reserve"] > cash:
        why["capital"] += 1
    else:
        path = event["paths"]["base"]
        if fuel and isinstance(path, str) and path in ("band", "empty"):
            why["retries"] += 1
            path = event["paths"]["delay"]
        if isinstance(path, str):
            require(path in ("band", "empty"), "PRIORITY_PATH")
            why[path] += 1
        else:
            why["trades"] += 1
            return True
    return False


def project(rows, name, case, ends):
    p, key = name.split("/")
    fuel = name == FUEL
    seq = [v for v in rows if v["day"] >= retry_watch.SINCE] if fuel else rows
    baseline = operate(seq, p, key, case=case, weekly=True)
    book = operate(retry(seq), p, key, case=case, weekly=True) if fuel else baseline
    opening = {v.begin: v for v in book.orders}
    closing = {v.end: v for v in book.orders if v.leg.reason != "open"}
    by_end = {}
    a = Counter()
    why = Counter()
    best = []
    peak = pos = dd = 0
    held = ""
    for end in ends:
        while pos < len(seq) and seq[pos]["day"] <= end:
            event = seq[pos]["events"].get(p, {}).get(key)
            t = opening.get(pos)
            require(attribution(why, event, held, prior.START + a["net"], fuel) == bool(t), "PRIORITY_ADMISSION")
            if t:
                require(not held, "PRIORITY_OVERLAP")
                held = "/".join(t.months)
                repeated = fuel and isinstance(seq[pos]["events"][p][key]["paths"]["base"], str)
                a.update(opened=1, retried=int(repeated), fee=t.priced.fee_in, slip=t.priced.slip_in)
            t = closing.get(pos)
            if t:
                require(held and held == "/".join(t.months), "PRIORITY_DELIVERY")
                held = ""
                net = t.priced.net
                a.update(
                    closed=1,
                    wins=int(net > 0),
                    realized=net,
                    breach=int(-net > t.cap),
                    fee=t.priced.fee_out,
                    slip=t.priced.slip_out,
                )
                if net > 0:
                    best = sorted([*best, net], reverse=True)[:3]
            a.update(days=1, net=book.net[pos], original=baseline.net[pos])
            peak = max(peak, a["net"])
            dd = max(dd, peak - a["net"])
            pos += 1
        item = {k: a[k] for k in CELLS}
        item.update(mark=a["net"] - a["realized"], dd=dd, ex3=a["realized"] - sum(best), held=held)
        require(item["opened"] - item["closed"] == bool(held) and (held or not item["mark"]), "PRIORITY_POSITION")
        item["reasons"] = {k: why[k] for k in REASONS}
        require(
            why["signals"] == sum(why[k] for k in ("occupied_signals", "trades", "budget", "capital", "band", "empty")),
            "PRIORITY_FLOW",
        )
        require(a["retried"] <= why["retries"], "PRIORITY_RETRIES")
        by_end[end] = item
    require(pos == len(seq), "PRIORITY_GAP")
    require(
        Counter({k: n for k, n in why.items() if k not in ("signals", "occupied_signals", "retries")}) == book.stages,
        "PRIORITY_STAGES",
    )
    return by_end


def timeline(rows, ends):
    return {name: {c: project(rows, name, c, ends) for c in CASES} for name in NAMES}


def accounts(rows):
    end = rows[-1]["day"] if rows else ""
    return {name: {c: v[end] for c, v in group.items()} for name, group in timeline(rows, [end]).items()}


def reconcile(by_name, end, snapshot, other=None):
    for name in (PP, CORN):
        for c in CASES:
            r = by_name[name][c][end]
            old = snapshot[name][c]
            require(
                all(r[k] == old[k] for k in (*CELLS[:-1], "dd", "mark", "ex3") if k != "retried"), "PRIORITY_PRIMARY"
            )
    if other is not None:
        for c in CASES:
            r = by_name[FUEL][c][end]
            a = other["policies"][FUEL][c]
            require(
                r["days"] == other["dates"]
                and r["retried"] == a["repeat"]
                and r["original"] == a["first"]["net"]
                and all(r[k] == v for k, v in a["retry"].items()),
                "PRIORITY_RETRY",
            )


def view(rows, reports, other):
    ends = [r[0] for r in reports]
    require(
        ends == sorted(set(ends)) and [v["day"] for v in rows] == [d for _, dates, _ in reports for d in dates],
        "PRIORITY_DATES",
    )
    history = timeline(rows, ends or [""])
    for end, _, snap in reports:
        reconcile(history, end, snap, other if end == ends[-1] else None)
    buf = StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        "周五 规则 策略 计分起点 成本 本周交易日 本周开仓 本周平仓 本周重试成交 本周费用及滑点元 本周净变化元 累计交易日 累计平仓 盈利笔数 重试成交 持仓合约 累计手续费元 累计滑点元 已实现元 浮动元 净额元 日末最大回撤元 剔除前三笔已实现元 超限数 同起点仅一次净额元 重试差额元".split()
        + ["本周" + v for v in REASONS.values()]
    )
    md = [
        "## 优先跟踪三条固定策略",
        "",
        f"聚丙烯和玉米从 {weekly_series.FIRST_SCORE} 交易日起计分。燃料油相对聚丙烯从 {retry_watch.SINCE} 起计分，10:30 在原价带外或无成交时才在 10:45 再试一次。两腿分别计费。",
        "",
        "| 策略 | 本周开仓 / 平仓 | 本周净变化 | 累计平仓 | 含浮动净额 | 成本加压净额 | 日末最大回撤 | 当前持仓 |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    changes = []
    previous = {}
    for end in ends or [""]:
        for name, group in history.items():
            fuel = name == FUEL
            for c, description in zip(CASES, ("基础", "加压"), strict=True):
                r = group[c][end]
                prev = previous.get((name, c), Counter())
                delta = {k: r[k] - prev[k] for k in CELLS}
                flow = {k: r["reasons"][k] - prev.get("reasons", {}).get(k, 0) for k in REASONS}
                previous[name, c] = r

                def money(v):
                    return f"{v / 100:.2f}" if r["days"] else ""

                if end:
                    writer.writerow(
                        [
                            end,
                            name,
                            NAMES[name],
                            retry_watch.SINCE if fuel else weekly_series.FIRST_SCORE,
                            description,
                            *[delta[k] for k in ("days", "opened", "closed", "retried")],
                            money(delta["fee"] + delta["slip"]),
                            money(delta["net"]),
                            *[r[k] for k in ("days", "closed", "wins", "retried", "held")],
                            *[money(r[k]) for k in ("fee", "slip", "realized", "mark", "net", "dd", "ex3")],
                            r["breach"],
                            money(r["original"]) if fuel else "",
                            money(r["net"] - r["original"]) if fuel else "",
                            *flow.values(),
                        ]
                    )
                if end == (ends[-1] if ends else "") and c == "base":
                    if not r["days"]:
                        md.append(f"| {NAMES[name]} | 尚无样本 | — | — | — | — | — | — |")
                    else:
                        changes.append(
                            "| "
                            + NAMES[name]
                            + " | "
                            + " | ".join(
                                str(flow[k])
                                for k in (
                                    "signals",
                                    "occupied_signals",
                                    "budget",
                                    "capital",
                                    "band",
                                    "empty",
                                    "unavailable",
                                    "idle",
                                )
                            )
                            + f" | {flow['retries']} / {delta['retried']} |"
                        )
                        md.append(
                            f"| {NAMES[name]} | {delta['opened']} / {delta['closed']} | {money(delta['net'])} | {r['closed']} | {money(r['net'])} | {money(group['stress'][end]['net'])} | {money(r['dd'])} | {r['held'] or '空仓'} |"
                        )
    if changes:
        md.extend(
            [
                "",
                "### 本周信号去向（基础成本）",
                "",
                "| 策略 | 信号 | 已持仓跳过 | 预算拦截 | 保证金不足 | 价格越界 | 无量 | 条件不可用日 | 空仓无信号日 | 重试 / 成交 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
                *changes,
                "",
                "信号数等于持仓跳过、预算拦截、保证金不足、价格越界、无量和开仓数之和。燃料油的价格越界和无量按最后一次尝试计，重试单列，不重复算信号。平仓当日不再开仓。",
            ]
        )
    f = history[FUEL]["base"][ends[-1] if ends else ""]
    md += [
        "",
        f"燃料油同起点只试一次净额 {f['original'] / 100:,.2f} 元，重试版多赚或少赚 {(f['net'] - f['original']) / 100:+,.2f} 元。累计重试成交 {f['retried']} 笔。"
        if f["days"]
        else "燃料油同起点比较尚无新增行情。",
        "",
        "[逐周明细](priority.csv)含已实现、浮动、手续费、滑点、剔除前三笔盈利和超限次数。基础和加压各自计费，均含未平持仓变化。加压将费用和每边滑点翻倍。三条独立核算，不合计收益。",
        "",
        "[三条策略的历史参照](../../evidence/arch-008/2026-12-23/session-study/watch.md)列出开仓间隔、连续亏损和滚动收益。历史成绩不计入新增验证。",
        "",
        "## 全部固定对照",
        "",
    ]
    return md, buf.getvalue().encode("utf-8-sig")
