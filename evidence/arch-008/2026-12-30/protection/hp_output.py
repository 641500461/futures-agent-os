"""Publish offline desktop views of the complete experiments and post-study execution checks."""

from __future__ import annotations

from collections import defaultdict
import argparse
from pathlib import Path
import json

from hp_rules import (
    HERE,
    PLAN,
    DAYS,
    BOTH,
    CASES,
    NAMES,
    CF,
    PP,
    CU,
    GROUP,
    ANCHOR,
    RAW,
    EXITS,
    CU_RULES,
    CF_RULES,
    PP_RULES,
    PRODUCT,
    title,
    publish,
    read,
    require,
    src,
)
from hp_book import build, schedule, BENCH, TRIAL
from hp_eval import PERIOD, CASH, SUMMARY
from hp_select import SEAL
from hp_audit import OUT as AUDIT, DISCOUNT
from hp_funnel import TABLE as STEPS, FILTER
from hp_windows import SUMMARY_WINDOWS, DATE_TESTS, PAIR
from hp_compare import OUT as COMPARISON, PLACEMENT
from hp_blocks import BLOCKS
from hp_collect import INDEX
from hp_tail import TABLE as WARNINGS, MONTHS
from hp_delivery import RESULT as DELIVERY, MONTHS as SLICES
from hp_cross import HOLD, POOLS, SAME, STRESS
from hp_copper import OUT as NIGHT, FRIDAYS, GAPS, SUMMARY as COPPER
from hp_slippage import TABLE as MINUTES, ANNUAL as BY_YEAR
from hp_stability import LIMIT, YEARS as ADVERSE, PAIR as FINALISTS, WINNERS
from slow_output import period, attribution, read_rows
from next_output import (
    venue_data,
    describe,
    EARLY,
    LATE,
    LABEL,
    WHY,
    FAILURES,
    REASONS,
    serial,
    filename,
    PORTFOLIO,
)
from protect_labels import content

CLOSING = {
    "none": "",
    "friday": "周五 14:45 退出。",
    "weak": "周五 14:30 的浮盈不足 1R，14:45 退出。",
    "strong": "周五 14:30 的浮盈达到 1R，14:45 退出。",
    "n21": "周五夜盘首个可成交开盘退出，目标时刻 21:00。",
    "n22": "周五 22:00 起首个可成交开盘退出。",
    "n00": "周六 00:45 起首个可成交开盘退出。",
    "night_weak": "周五夜盘 22:00 相对日盘收盘走弱才在 22:15 退出。",
}
TRAIL = {
    "lock": "沿用原来的止损规则。",
    "half_day": "每日收盘浮盈达到 1R 后，上调保护线至保留一半最高收盘浮盈。",
    "half_q": "每根完整 15 分钟 K 线收盘浮盈达到 1R 后，从下一根开始保护一半最高收盘浮盈。",
    "tight": "日末最高收盘浮盈达到 2R 后，把跟踪距离收窄到 1R。",
    "atr": "每日用最新五日平均真实波幅更新跟踪距离，限制为 1R 至 3R，止损只向有利方向移动。",
}
LONG = {
    "PL3": "过去 10 日上涨，夜盘收盘低于昨收，白盘首小时收阳并收复昨收。",
    "PL5": "过去 5 日下跌，首小时跌穿此前五日低点，收阳且收复昨收。",
    "union": "PL3 与 PL5 共享一个时钟，每周只投递最早的一次原始信号。",
}


def heading(k, info):
    if k == "audit-F":
        return dict(
            title="周五 14:45 退出", style="周五对照", desc=describe("C05")["desc"] + " 周五持仓在 14:45 退出。"
        )
    if info["kind"] == "anchor":
        return describe(k)
    q = info["rule"]
    p = PRODUCT[q]
    root = RAW[q]
    label = title(q)
    note = ""
    if info["kind"] == "overlay":
        note = " 与原有 " + info["reference"] + " 共用一个仓位，信号同时出现时原策略优先。"
        label = "同仓 · " + label
    if p == CU:
        _, trail, clock = CU_RULES[q]
        text = describe("C05")["desc"] + " " + TRAIL[trail] + CLOSING[clock]
        if clock in ("n21", "n22", "n00"):
            text += " 无夜盘时顺延到下一次可执行开盘。此前止损及到期退出仍有效。"
        style = "浮盈与离场"
    elif p == CF:
        text = CF_RULES[root][1] + " 只做空，每条规则两次提交至少相隔 10 个交易日。"
        if q.endswith("X"):
            text += "持仓收盘突破前 5 日最高，或连续两日收在各自此前 10 日均价之上，下一交易日首个可执行开盘退出。"
        text += (
            "10:00 判断、10:30 尝试开仓，1 倍日 ATR14 初始止损，按最有利收盘价跟踪 2R，最长到第 20 个后续交易日开盘。"
        )
        style = "空头波段"
    else:
        _, base, gate, exit_kind = PP_RULES[q]
        text = (
            LONG[base]
            + {
                "none": "",
                "weekly": "上周末同一合约四周均线高于八周均线。",
                "volume": "首小时成交量大于昨日同期。",
                "oi": "首小时相对昨收" + ("增仓。" if base == "PL3" else "减仓。"),
            }[gate]
        )
        text += " 原始信号每周只取第一次，10:00 判断、10:30 尝试开仓，0.75 倍日 ATR14 初始止损，跟踪 2R，2R 止盈。"
        text += (
            "当日 14:45 退出。"
            if exit_kind == "daycap"
            else ("日末浮盈达到 1R 后保护开仓价。" if exit_kind == "protect" else "") + "最长到第 4 个后续交易日开盘。"
        )
        style = "中短期多头"
    return dict(title=label, style=style, desc=text + note, root=root, age=EXITS[p]["age"])


def source_data():
    ref = read(SUMMARY)
    a = ref["accounts"]
    for k, v in a.items():
        v.update(heading(k, v))
    tests = read_rows(DATE_TESTS)
    windows = read_rows(PAIR)
    require(len(tests) == 2392 and len(windows) == 624, "SIZES")
    pairs = {}
    raw = read(COMPARISON)
    blocks = read(BLOCKS)
    for w in windows:
        y = str(w["restart"])
        c = w["cost"]
        k = w["rule"]
        kind = w["comparison"]
        document = raw[kind][k][y][c]
        row = document["row"]
        require(all(row[f] == w[f] for f in ("rule", "before", "after", "cost", "restart")), "PAIR")
        pairs.setdefault(k, {}).setdefault(y, {}).setdefault(c, {})[kind] = dict(
            **row,
            annual=document["annual"],
            interval=document.get("bounds", []),
            windows=w,
            partition=blocks[k][y][c][kind],
            shadow=document["shadow"],
            effects=document["impacts"]["changes"],
        )
    # Fixed product landing views, never a promotion.
    best = {CU: "FN21", CF: "CW1", PP: "PL3"}
    venues = venue_data()
    for p, values in read(INDEX)["coverage"].items():
        require(venues[p]["bars"] == values["main_5m"] and venues[p]["ready"] == values["ready"], "SOURCE_COUNTS")
    return dict(
        summary=ref,
        metrics=read(CASH)["accounts"],
        rolling=read(SUMMARY_WINDOWS),
        audit=read(AUDIT),
        nomination=read(SEAL)["rules"],
        venues=venues,
        picks=best,
        placement=read(PLACEMENT),
        warnings=read_rows(WARNINGS),
        months=read_rows(MONTHS),
        cotton=read_rows(DISCOUNT),
        years=tests,
        comparisons=pairs,
        funnel=read_rows(STEPS),
        veto=read_rows(FILTER),
        pooled=read_rows(POOLS),
        shared=read_rows(SAME),
        original=read_rows(HOLD),
        erosion=read_rows(STRESS),
        deliveries=read_rows(DELIVERY),
        slices=read_rows(SLICES),
        copper=read_rows(COPPER),
        friday=read_rows(FRIDAYS),
        seams=read_rows(GAPS),
        night=read(NIGHT),
        waits=read_rows(MINUTES),
        minute_years=read_rows(BY_YEAR),
        limit=read_rows(LIMIT),
        adverse=read_rows(ADVERSE),
        finalists=read(FINALISTS),
        winners=read_rows(WINNERS),
        labels=dict(
            why=WHY,
            scenarios=LABEL,
            failed=FAILURES,
            early=EARLY,
            late=LATE,
            reasons={
                **REASONS,
                "invalid": "趋势失效",
                "shield": "日盘保护",
                "calendar": "周五日盘退出",
                "night": "夜盘退出",
                "review": "条件性周五退出",
                "day": "日内退出",
                "ratchet": "跟踪止损生效",
            },
        ),
    )


def panel(p, data, agendas, tables, pace):
    names = [k for k in BENCH if data["summary"]["accounts"][k]["product"] == p] if p != PORTFOLIO else ["original"]
    ref = data["summary"]
    records = {}
    intern = {}
    for k in names:
        periods = {}
        trials = {}
        original = ref["accounts"][k]
        for y, key in PERIOD.items():
            entries = data["metrics"][k][key]
            periods[str(y)] = {c: period(agendas, k, y, c, entries[c], tables, intern) for c in BOTH}
            trials[str(y)] = {}
            for c in CASES:
                row = entries[c]
                z = {
                    f: row[f]
                    for f in ("trades", "net", "gross", "fee", "slip", "penalty", "dd", "breach", "ex1", "safe")
                }
                trials[str(y)][c] = z
                tables["scenarios"].append(dict(account=k, restart=y, case=c, **z))
        records[k] = dict(
            original,
            periods=periods,
            scenarios=trials,
            rolling=data["rolling"][k],
            nomination=data["nomination"].get(k),
            attribution=attribution(data["audit"][k]) if k in data["audit"] else None,
        )
        if k in TRIAL:
            e = records[k]["nomination"]
            z = original["baseline"]["2021"]["stress"]
            late = original["baseline"]["2025"]["stress"]
            tables["screen"].append(
                dict(
                    account=k,
                    product=PRODUCT[k],
                    title=original["title"],
                    discovery=e["discovery"]["net"],
                    check=e["check"]["net"],
                    early_pass=int(original["screened"]),
                    failure_list="|".join(original["early_failures"]),
                    stress=z["net"],
                    count=z["trades"],
                    dd=z["dd"],
                    drop_one=z["ex1"],
                    drop_three=z["ex3"],
                    extra_tick=z["extra_tick_fixed"],
                    **original["stress_delay"],
                    late=late["net"],
                    late_trades=late["trades"],
                    late_drop_one=late["ex1"],
                    late_failures="|".join(original["later_failures"]),
                    full_failures="|".join(original["gate"]["failed"]),
                    qualified=int(original["qualified"]),
                )
            )
        if pace:
            pace.pace()
    suitable = set(names) if p != PORTFOLIO else set(BENCH)
    relevant = p == CU or p == PORTFOLIO
    return dict(
        page=p,
        days=DAYS,
        labels=data["labels"],
        picks=data["picks"],
        venues=data["venues"],
        summary=ref,
        placement=data["placement"],
        anchors=ANCHOR,
        records=records,
        pairs={
            k: {
                y: {
                    c: {
                        f: {q: x for q, x in fields.items() if p != PORTFOLIO or q != "effects"}
                        for f, fields in kinds.items()
                    }
                    for c, kinds in both.items()
                }
                for y, both in starts.items()
            }
            for k, starts in data["comparisons"].items()
            if k in suitable
        },
        years=[r for r in data["years"] if r["account"] in names],
        funnel=[r for r in data["funnel"] if r["account"] in suitable],
        pooled=[v for v in data["pooled"] if p == PORTFOLIO or v["product"] == p],
        veto=data["veto"] if p == PP else [],
        original=data["original"] if p == PORTFOLIO else [],
        shared=[r for r in data["shared"] if r["left"] in names],
        warnings=[v for v in data["warnings"] if v["account"] in suitable],
        months=[r for r in data["months"] if r["rule"] in names],
        deliveries=[v for v in data["deliveries"] if v["rule"] in names],
        slices=[v for v in data["slices"] if v["rule"] in names],
        erosion=[v for v in data["erosion"] if v["account"] in suitable],
        copper=data["copper"] if relevant else [],
        friday=data["friday"] if p == CU else [],
        seams=data["seams"] if p == CU else [],
        night=data["night"] if relevant else {},
        finalists=data["finalists"] if relevant else {},
        limit=data["limit"] if relevant else [],
        adverse=data["adverse"] if relevant else [],
        winners=[v for v in data["winners"] if v["account"] in suitable],
        waits=data["waits"] if relevant else [],
        minute_years=data["minute_years"] if p == CU else [],
        protections={
            f"{k}.{i}": v for (i, product, k), v in data["protection"].items() if product == p and k in names and v
        },
        cotton=[r for r in data["cotton"] if r["account"] in names],
        nomination={k: v for k, v in data["nomination"].items() if k in suitable},
        tickets=[json.loads(v) for v in intern],
        currency="fen",
        decision="pure_script",
        source=PLAN["inputs"],
        promotion_eligible=False,
    )


def save(check=False, out=HERE):
    t = build()
    a = schedule(t)
    data = source_data()
    data["protection"] = t.review
    tables = defaultdict(list)
    pace = src.Pacer()
    for venue in (*GROUP, PORTFOLIO):
        body = panel(venue, data, a, tables, pace)
        publish(out / filename(venue), (serial(body) + "\n").encode(), check)
        print(venue, len(body["records"]), len(body["tickets"]), flush=True)
    for p, v in data["venues"].items():
        for d, u, w, x, y in v["rolls"]:
            tables["rolls"].append(dict(product=p, day=d, old=u, new=w, old_later=x, new_later=y))
    for t, rows in tables.items():
        publish(out / (t + ".csv"), content(rows), check)
    print({k: len(r) for k, r in tables.items()})


def show(check=False, out=HERE):
    shell = (HERE / "hp.html.in").read_text()
    js = (HERE / "hp.js.in").read_text()
    for p in (PORTFOLIO, *GROUP):
        body = read(out / filename(p))
        dest = "compare.html" if p == PORTFOLIO else "products/" + p + "-report.html"
        title = "周五夜盘、棉花空头与聚丙烯收复" if p == PORTFOLIO else NAMES[p] + "历史策略复核"
        page = shell.replace("@@TITLE@@", title).replace("@@SCRIPT@@", js).replace("@@DATA@@", serial(body))
        require("@@" not in page, "TEMPLATE")
        publish(out / dest, page.encode(), check)
        print(dest, len(page), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--part", choices=("data", "pages", "both"), default="both")
    cli.add_argument("--verify", action="store_true")
    cli.add_argument("--out", type=Path, default=HERE)
    args = cli.parse_args()
    if args.part != "pages":
        save(args.verify, args.out)
    if args.part != "data":
        show(args.verify, args.out)
