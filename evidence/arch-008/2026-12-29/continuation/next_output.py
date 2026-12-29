"""Build compact Chinese desktop reports and auditable per-market cash tables."""

from __future__ import annotations
from pathlib import Path
from collections import defaultdict
import argparse
import csv
import json

from next_rules import (
    DAYS,
    HERE,
    START,
    GROUP,
    NAMES,
    CORE,
    CU,
    CF,
    SPECS,
    EXITS,
    BY_PRODUCT,
    BOTH,
    CASES,
    PLAN,
    FIRST,
    read,
    publish,
    src,
    require,
)
from next_collect import INDEX
from next_audit import OUT as AUDIT
from next_overlap import LEDGER
from next_book import build, measured, operate
from next_eval import SUMMARY, CASH, POOL, PRODUCT, schedule, run
from next_compare import OUT as COMPARISON
from next_regime import OUT as COPPER
from next_increment import OUT as PAIRS
from next_fees import OUT as FEES
from next_closing import OUT as CLOSING
from next_calendar_stress import PANEL as ADDITIONAL
from next_select import SEAL
from next_windows import SUMMARY_WINDOWS
from next_placement import OUT as PLACEMENT
from comp_output import product_info
from quality_output import detail_ticket
from size_output import serial, WHY, LABEL, REASONS, FAILURES, DESCRIPTIONS
from protect_labels import content

PORTFOLIO = "pool"
PERIOD = {2021: "metrics", 2023: "recent", 2025: "late"}
EARLY = dict(
    discovery_sample="前三年少于 12 笔",
    winning_years="前三年盈利不足两年",
    without_best="前三年去最大盈利单后不赚钱",
    check_sample="2024 年不足两笔",
    check_net="2024 年未盈利",
    all_delays="至少一档延迟亏损或持平",
    risk="实际亏损越过预算或资金不足",
)
LATE = dict(
    profit="后两年没有逐年盈利",
    counts="后两年至少一年不足两笔",
    without_best="后段去最大盈利单后不赚钱",
    funding="后段风险或资金越限",
)
ORIGINAL = {
    CORE[p]: "原策略 · " + v for p, v in zip(GROUP, ("棉花动量与突破", "沪铜突破保护", "聚丙烯回抽空"), strict=True)
}
LABEL = {
    **LABEL,
    "delay": "延后 15 分钟",
    "combined": "延后 15 分钟并加压",
    "plus5_base": "延后 5 分钟",
    "plus5_stress": "延后 5 分钟并加压",
    "plus10_base": "延后 10 分钟",
    "plus10_stress": "延后 10 分钟并加压",
    "quarter": "15 分钟撮合",
    "supp_delay": "仅新规则延后 15 分钟并加压",
}


def describe(k):
    if k == "C05":
        return dict(
            title="上轮对照 · 顺势过夜回撤",
            style="中期跟踪",
            desc="近 20 日和 60 日方向一致，夜盘逆向。首小时回到昨收趋势一侧并同向推进，10:00 判断，10:30 尝试入场。初始止损为 14 日 ATR 的 50%，日末收盘浮盈达 1R 后保本，并以 2R 跟踪。最多延续 12 个交易日。",
        )
    if k in ORIGINAL:
        return dict(title=ORIGINAL[k], style="原策略", desc=DESCRIPTIONS[k])
    if k == POOL:
        return dict(
            title="五品种原组合", style="原组合", desc="保留原信号、风险预算和单仓顺序。仅原聚丙烯按预算分配手数。"
        )
    r = SPECS[k]
    idx = GROUP.index(r["p"])
    e = EXITS[r["style"]]
    cap = e["dist_pct"][idx]
    return dict(
        title=r["title"],
        style=e["label"],
        desc=r["desc"],
        timing=r["slot"],
        distance=cap,
        age=e["age"],
        exit=e["kind"],
    )


def chosen(report, p):
    names = BY_PRODUCT[p]
    return min(names, key=lambda k: (not report[k]["screened"], -report[k]["baseline"]["2021"]["stress"]["net"], k))


def venue_data():
    old = product_info()
    coverage = read(INDEX)["coverage"]
    for p in GROUP:
        v, a = old[p], coverage[p]
        require(v["bars"] == a["main_5m"] and v["ready"] == a["ready"] and v["days"] == len(DAYS), "BARS")
        v["later_empty"] = a.get("later_empty_5m", 0)
        if p == CF:
            v["terms"] = {
                **v["terms"],
                "configured": list(v["terms"]["fees"]),
                "fees": ["4.30 元/手", "4.30 元/手", "4.30 元/手"],
            }
    return {p: old[p] for p in GROUP}


def ticket_index(w, b, c, tags, tables, intern):
    order_refs = []
    for o in b.orders:
        t = detail_ticket(w, o, c)
        t["date"] = DAYS[t["i"]]
        t["carry"] = getattr(o.leg, "carry", [])
        t["review"] = w.paths[o.signal.key]["base"].get("checks", [])
        require(
            len(t["trace"]) == len(t["marks"]) and sum(t["marks"]) == t["net"] == t["gross"] - sum(t["cost"]), "TICKET"
        )
        token = serial(t)
        ordinal = intern.setdefault(token, len(intern))
        order_refs.append([ordinal, o.before, o.cap])
        tables["orders"].append(
            dict(
                **tags,
                date=t["date"],
                product=t["p"],
                signal=t["k"],
                month=t["contract"],
                side=t["side"],
                lots=t["n"],
                start_minute=t["start"],
                end_minute=t["end"],
                reason=t["why"],
                gross=t["gross"],
                fee=sum(t["cost"][:2]),
                slip=sum(t["cost"][2:]),
                net=t["net"],
                before=o.before,
                cap=o.cap,
                risk=t["used"],
                reserve=t["funded"],
                margin=t["margin"],
                overnights=len(t["marks"]) - 1,
                gap=t["gap"],
                over_cap=int(-t["net"] > o.cap),
                over_plan=int(-t["net"] > o.risk),
            )
        )
    return order_refs


def period(agendas, k, y, c, m, tables, intern):
    journal = []
    b = (
        operate(agendas[k, False], c, y, journal=journal, check=True)
        if k in CALENDAR_CODES
        else run(agendas, k, c, y, journal=journal, check=True)
    )
    check = measured(b)
    require(all(m[f] == amount for f, amount in check.items()) and b.cash - START == m["net"], "LEDGER")
    tags = dict(account=k, restart=y, cost=c)
    orders = ticket_index(agendas[k, False], b, c, tags, tables, intern)
    rejects = []
    for s, cash, cap, target, qty, got, risk, reserve, code in journal:
        if not got:
            rejects.append([s.i, s.k, s.cut, s.risk, s.reserve, cap, code])
    require(len(rejects) + len(orders) == m["signals"], "SCHEDULE")
    annual = []
    for year, amount in m["annual"].items():
        trades = [o for o in b.orders if DAYS[o.signal.i][:4] == year]
        gross = sum(sum(u[0] for u in o.leg.marks) for o in trades)
        fee = sum(o.priced.fee_in + o.priced.fee_out for o in trades)
        slip = sum(o.priced.slip_in + o.priced.slip_out for o in trades)
        require(amount == sum(o.priced.net for o in trades) == gross - fee - slip, "YEAR")
        annual.append(
            dict(
                year=year,
                count=len(trades),
                wins=sum(o.priced.net > 0 for o in trades),
                lots=sum(o.quantity for o in trades),
                gross=gross,
                fee=fee,
                slip=slip,
                net=amount,
            )
        )
        tables["annual"].append({**tags, **annual[-1]})
    tables["summary"].append(
        {
            **tags,
            **{
                key: m[key]
                for key in (
                    "signals",
                    "trades",
                    "lots",
                    "net",
                    "gross",
                    "fee",
                    "slip",
                    "pct",
                    "dd",
                    "dd_pct",
                    "winrate",
                    "factor",
                    "positive_years",
                    "ex1",
                    "ex3",
                    "after_year",
                    "after_both",
                    "extra_tick_fixed",
                    "omit_best",
                    "breach",
                    "peak_risk",
                    "peak_reserve",
                    "peak_margin",
                    "margin_days",
                    "safe",
                )
            },
            **{
                key: m["flow"].get(key, 0)
                for key in ("held", "budget", "band", "empty", "capital", "competing", "joint")
            },
        }
    )
    return dict(
        annual=annual,
        orders=orders,
        rejected=rejects,
        checks=m["margin_test"],
        flow=m["flow"],
        net=[[i + FIRST[y], v] for i, v in enumerate(b.net) if v],
    )


def source_data():
    report = read(SUMMARY)
    a = report["accounts"]
    for k, v in a.items():
        v.update(describe(k))
    return dict(
        summary=report,
        metrics=read(CASH)["accounts"],
        rolling=read(SUMMARY_WINDOWS),
        audit=read(AUDIT),
        placement=read(PLACEMENT),
        displacement=read(LEDGER),
        nomination=read(SEAL)["rules"],
        venues=venue_data(),
        picks={p: chosen(a, p) for p in GROUP},
        labels=dict(
            why=WHY,
            scenarios=LABEL,
            reasons={**REASONS, "shield": "14:30 保护退出", "calendar": "休市前退出"},
            failed=FAILURES,
            early=EARLY,
            late=LATE,
        ),
        comparison=read(COMPARISON),
        copper=read(COPPER),
        paired=read(PAIRS),
        cost_study=read(FEES),
        closing=read(CLOSING)["accounts"],
    )


def attribution(audit):
    return {
        y: {
            c: dict(
                rows["metrics"],
                missed={f: v for f, v in rows["omission"].items() if f != "series"},
                sensitivity={f: v for f, v in rows["concentration"].items() if f not in ("halves", "annual")},
            )
            for c, rows in z.items()
        }
        for y, z in audit.items()
    }


CALENDAR_CODES = {"audit-H": "非周末休市前退出", "audit-F": "周五退出", "audit-B": "周五和休市前退出"}


def supplementary(t, data, agendas):
    """Surface post-study diagnostics separately, never merge them into the screening set."""
    from next_closing import calendars, archive
    from next_calendar_stress import OUT as TESTED
    from next_eval import levels
    from solo_audit import context, concentration, ticket

    cases = read(TESTED)["accounts"]
    variants, _ = calendars(t, archive())
    diagnostic = {}
    for code, title in CALENDAR_CODES.items():
        key = code[-1]
        r = cases[key]
        w = agendas[code, False] = variants[key]
        data["metrics"][code] = r
        data["rolling"][code] = r["rolling"]
        details = data["audit"][code] = {}
        for year, label in PERIOD.items():
            group = details[str(year)] = {}
            for c in BOTH:
                b = operate(w, c, year)
                rows = [ticket(o) for o in b.orders]
                m = context(rows)
                m["double_adverse"] = m["net"] + m["unfavorable"]
                group[c] = dict(metrics=m, omission=r[label][c]["omission"], concentration=concentration(b, rows))
        diagnostic[code] = dict(
            title=title,
            kind="calendar",
            product=CU,
            style="事后诊断",
            desc="只在 C05 的原信号上改变退出时点。"
            + title
            + "，按 14:45 尝试离场。看到 2024 年损失后追加，仅用于检验对休市风险的敏感度，不能参与原规则排名。",
            screened=False,
            qualified=False,
            gate=r["gate"],
            early_failures=r["early"],
            late_failures=r["later"],
            bounds=r["bounds"],
            recent_bounds=r["recent_bounds"],
            baseline={str(y): {c: levels(r[label][c]) for c in BOTH} for y, label in PERIOD.items()},
        )
    data["diagnostic"] = diagnostic


def panel(p, data, agendas, tables, pace):
    individual = p != PORTFOLIO
    names = (*BY_PRODUCT[p], *(["C05", *CALENDAR_CODES] if p == CU else []), CORE[p]) if individual else (POOL,)
    ref = data["summary"]
    records = {}
    intern = {}
    auxiliary = defaultdict(list)
    for k in names:
        book_tables = auxiliary if k in CALENDAR_CODES else tables
        periods = {}
        trials = {}
        original = data["diagnostic"][k] if k in CALENDAR_CODES else ref["accounts"][k]
        for y, key in PERIOD.items():
            entries = data["metrics"][k][key]
            periods[str(y)] = {c: period(agendas, k, y, c, entries[c], book_tables, intern) for c in BOTH}
            trials[str(y)] = {}
            for c in CASES:
                row = entries[c]
                z = {
                    f: row[f]
                    for f in ("trades", "net", "gross", "fee", "slip", "penalty", "dd", "breach", "ex1", "safe")
                }
                trials[str(y)][c] = z
                book_tables["scenarios"].append(dict(account=k, restart=y, case=c, **z))
        records[k] = dict(
            original,
            periods=periods,
            paired=data["paired"][k]["by"] if k in SPECS else None,
            scenarios=trials,
            rolling=data["rolling"][k],
            nomination=data["nomination"].get(k),
            attribution=attribution(data["audit"][k]) if k in data["audit"] else None,
        )
        if k in SPECS:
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
                    **original["stress_delays"],
                    late=late["net"],
                    late_trades=late["trades"],
                    late_drop_one=late["ex1"],
                    late_failures="|".join(original["late_failures"]),
                    full_failures="|".join(original["gate"]["failed"]),
                    qualified=int(original["qualified"]),
                )
            )
        if pace:
            pace.pace()
    for table, rows in auxiliary.items():
        tables["diagnostic-" + table].extend(rows)
    return dict(
        **({"year_checks": year_panel()} if p == PORTFOLIO else {}),
        page=p,
        diagnostic=data["diagnostic"] if p == CU else {},
        calendar_summary=read(ADDITIONAL) if p in (CU, PORTFOLIO) else None,
        days=DAYS,
        labels=data["labels"],
        picks=data["picks"],
        venues=data["venues"],
        summary=ref,
        placement=data["placement"],
        displacement=data["displacement"],
        anchors=PLAN["anchors"],
        comparison={
            k: {y: {c: slim(s[c], individual) for c in BOTH} for y, s in by.items() if individual or y == "2021"}
            for k, by in data["comparison"]["details"].items()
            if not individual or k in names
        },
        copper=data["copper"] if p in (CU, PORTFOLIO) else None,
        costs={
            k: data["cost_study"][k]
            for k in data["cost_study"]
            if k in names or (p == PORTFOLIO and k in ("CF2", "FL"))
        },
        closures={
            y: {
                c: {k: {f: a for f, a in info.items() if f not in ("impact", "flow")} for k, info in rows.items()}
                for c, rows in by.items()
                if c in BOTH
            }
            for y, by in data["closing"].items()
        }
        if p in (CU, PORTFOLIO)
        else None,
        records=records,
        tickets=[json.loads(v) for v in intern],
        currency="fen",
        decision="pure_script",
        source=PLAN["inputs"],
        promotion_eligible=False,
    )


def slim(v, individual):
    def trim(a):
        return {k: a[k] for k in ("trades", "net", "ex1", "dd", "safe", "annual")} if a else None

    e = v["effect"]
    return dict(
        ref=v["ref"],
        available=v["available"],
        before=trim(v["before"]),
        after=trim(v["after"]),
        shadow=trim(v["shadow"]),
        delta=v["diff"]["delta"],
        increment=v["diff"]["annual"],
        interval=[{k: r[k] for k in ("low", "corrected", "joint")} for r in v.get("paired", [])],
        effect={k: r for k, r in e.items() if individual or k != "changes"},
    )


def year_panel():
    out = {}
    with (HERE / "year-checks.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            code = row["account"]
            book = out.setdefault(code, {"anchor": row["anchor"]})
            group = book.setdefault(row["cost"], {}).setdefault(row["period"], {})
            year = row["year"] or "full"
            require(book["anchor"] == row["anchor"] and year not in group, "YEAR_UNIQUE")
            group[year] = {k: int(row[k]) for k in ("trades", "net", "dd", "ex3", "nights", "exposed_sessions")}
    require(len(out) == 46, "YEAR_PANEL")
    return out


def filename(p):
    return "portfolio-result.json" if p == PORTFOLIO else "products/" + p + "-result.json"


def save(check=False, out=HERE):
    t = build()
    a = schedule(t)
    data = source_data()
    supplementary(t, data, a)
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
    shell = (HERE / "next.html.in").read_text()
    js = (HERE / "next.js.in").read_text()
    for p in (PORTFOLIO, *GROUP):
        body = read(out / filename(p))
        dest = "compare.html" if p == PORTFOLIO else "products/" + p + "-report.html"
        title = "三品种策略复核" if p == PORTFOLIO else NAMES[p] + "策略复核"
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
