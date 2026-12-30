"""Export offline Chinese desktop reports, including rejected entries and day-level execution traces."""

from __future__ import annotations
import argparse
from pathlib import Path
from collections import defaultdict
import json

from reg_rules import (
    HERE,
    PLAN,
    DAYS,
    BOTH,
    CASES,
    NAMES,
    CF,
    PP,
    CU,
    SPECS,
    EXITS,
    ANCHOR,
    publish,
    read,
    require,
    src,
)
from reg_book import build, schedule, PRODUCT, BENCH, SOURCE, SEGMENTS, TRIAL
from reg_eval import PERIOD, CASH, SUMMARY
from reg_select import SEAL
from reg_audit import OUT as AUDIT, DISCOUNT
from reg_funnel import TABLE as STEPS, FILTER
from reg_windows import SUMMARY_WINDOWS, DATE_TESTS, PAIR
from reg_compare import OUT as COMPARISON, PLACEMENT
from reg_blocks import BLOCKS
from reg_states import OUT as STATES, DATES
from reg_scale import CASES_TABLE, EFFECTS, JOURNAL, VERDICT
from reg_collect import INDEX
from reg_tail import TABLE as WARNINGS, MONTHS
from reg_gap import TABLE as GAPS, CASES as EXCESS
from reg_sensitivity import RESULT as STABILITY, CUTOFF, COTTON_CHECK
from reg_family import TABLE as FAMILIES, PANEL as FAMILY_SUMMARY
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

GROUP = (CF, PP, CU)


def heading(k, info):
    kind = info["kind"]
    if k == "audit-F":
        return dict(
            title="C05 周五退出",
            style="隔周比较",
            desc=describe("C05")["desc"] + " 若周五仍有仓位则于 14:45 退出，允许空出的仓位承接新信号。",
        )
    if kind == "anchor":
        return describe(k)
    if kind == "state":
        base, _, _ = SEGMENTS[k]
        state = k.split("-")[-1]
        label = {
            "low": "低波动",
            "mid": "中波动",
            "high": "高波动",
            "contract": "波幅收缩",
            "normal": "波幅平稳",
            "expand": "波幅扩张",
        }[state]
        return dict(
            title=label + " · " + ("周五退出" if base == "audit-F" else "C05"),
            style="分组重算",
            desc="只接受入场前属于"
            + label
            + "组的信号，独立重算仓位和盈亏。"
            + describe("C05")["desc"]
            + (" 另于周五 14:45 退出。" if base == "audit-F" else ""),
        )
    code = info["rule"]
    root = SOURCE[code]
    spec = SPECS[root]
    cotton = spec["p"] == CF
    variant = code[len(root) :]
    age = EXITS[spec["style"]]["age"]
    label = {"": "", "V": " · 入场过滤", "X": " · 失效退出", "VX": " · 双过滤"}[variant]
    note = (
        " 与 " + info["reference"] + " 共用一个仓位，按信号时间排序，同一时刻原策略优先。" if kind == "overlay" else ""
    )
    if cotton:
        clock = "同一规则每隔至少 10 个交易日提交一次。"
        width = "1 倍"
        if "V" in variant:
            clock += "若昨收高于 MA20 且 MA5 比五日前上升，或首小时收盘高于前 5 日最高，跳过本次空头。"
        if "X" in variant:
            clock += "持仓收盘突破前 5 日最高，或连续两日收在各自此前 10 日均价之上，下一交易日首个可执行开盘退出。"
    else:
        clock = "每个自然周只取同一规则第一个信号。一手在 2R 止盈，分批方案另列。"
        width = "0.75 倍"
    return dict(
        title=("同仓 · " if kind == "overlay" else "") + spec["title"] + label,
        style="空头波段" if cotton else "中短期多头",
        desc=spec["desc"]
        + clock
        + "10:00 判断，10:30 尝试开仓。初始止损为 "
        + width
        + "日 ATR14，按最有利收盘价跟踪两倍初始止损距离，最迟于第 "
        + str(age)
        + " 个后续交易日开盘退出。"
        + note,
        age=age,
        root=root,
        variant=variant,
    )


def source_data():
    ref = read(SUMMARY)
    a = ref["accounts"]
    for k, v in a.items():
        v.update(heading(k, v))
    tests = read_rows(DATE_TESTS)
    windows = read_rows(PAIR)
    require(len(tests) == 2496 and len(windows) == 522, "SIZES")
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
    best = {
        p: min(
            (k for k in TRIAL if PRODUCT[k] == p),
            key=lambda k: (not a[k]["screened"], -a[k]["baseline"]["2021"]["stress"]["net"], k),
        )
        for p in (CF, PP)
    }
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
        picks={**best, CU: "C05"},
        placement=read(PLACEMENT),
        families=[r for r in read_rows(FAMILIES) if r["cost"] in BOTH],
        family_gates=read(FAMILY_SUMMARY),
        gap=read_rows(GAPS),
        excess=read_rows(EXCESS),
        warnings=read_rows(WARNINGS),
        months=read_rows(MONTHS),
        stability=read(STABILITY),
        ages=read_rows(CUTOFF),
        identical=read_rows(COTTON_CHECK),
        states=read(STATES),
        signals=read_rows(DATES),
        comparisons=pairs,
        years=tests,
        funnel=read_rows(STEPS),
        veto=read_rows(FILTER),
        pp=[r for r in read_rows(CASES_TABLE) if r["cost"] in BOTH],
        effects=[r for r in read_rows(EFFECTS) if r["cost"] in BOTH],
        legs=read_rows(JOURNAL),
        quality=read(VERDICT),
        cotton=read_rows(DISCOUNT),
        labels=dict(
            why=WHY,
            scenarios=LABEL,
            reasons={**REASONS, "invalid": "趋势失效", "shield": "14:30 保护退出", "calendar": "周五退出"},
            failed=FAILURES,
            early=EARLY,
            late=LATE,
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
    if p in (PORTFOLIO, CU):
        suitable.update(data["states"]["2021"]["base"])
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
        families=data["families"] if p != CU else [],
        family_gates=data["family_gates"] if p != CU else {},
        gap=data["gap"] if p == PP else [],
        excess=data["excess"] if p in (PP, PORTFOLIO) else [],
        warnings=data["warnings"] if p in (PP, PORTFOLIO) else [],
        months=[r for r in data["months"] if r["rule"] in names],
        stability=data["stability"],
        ages=data["ages"] if p == PP else [],
        identical=data["identical"] if p == CF else [],
        states=data["states"] if p in (CU, PORTFOLIO) else {},
        signals=data["signals"] if p == CU else [],
        veto=data["veto"] if p in (CF, PORTFOLIO) else [],
        pp=data["pp"] if p in (PP, PORTFOLIO) else [],
        effects=data["effects"] if p in (PP, PORTFOLIO) else [],
        legs=data["legs"] if p == PP else [],
        quality=data["quality"] if p == PP else {},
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


def timing(page, body):
    """These signed differences are post-screen descriptions, outside the strategy results."""
    if page == PORTFOLIO:
        return {}
    records = body["records"]
    rules = {"all"} if page == CU else set(body["nomination"])
    return dict(
        cross=read_rows(HERE / "friday-groups.csv") if page == CU else [],
        moves=read_rows(HERE / "friday-dates.csv") if page == CU else [],
        delivery=[
            v
            for v in read_rows(HERE / "delivery-summary.csv")
            if v["rule"] in (records if v["kind"] == "account" else rules)
        ],
        months=[v for v in read_rows(HERE / "paired-months.csv") if v["rule"] in rules],
    )


def show(check=False, out=HERE):
    shell = (HERE / "reg.html.in").read_text()
    js = (HERE / "reg.js.in").read_text()
    for p in (PORTFOLIO, *GROUP):
        body = read(out / filename(p))
        dest = "compare.html" if p == PORTFOLIO else "products/" + p + "-report.html"
        title = "波动、趋势失效与分批止盈" if p == PORTFOLIO else NAMES[p] + "历史策略复核"
        page = shell.replace("@@TITLE@@", title).replace("@@SCRIPT@@", js).replace("@@DATA@@", serial(body))
        page = page.replace("@@TIMING@@", serial(timing(p, body)))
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
