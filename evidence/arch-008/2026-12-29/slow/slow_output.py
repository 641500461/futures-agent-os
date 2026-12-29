"""Export offline Chinese desktop reports, including rejected entries and day-level execution traces."""

from __future__ import annotations
import argparse
from pathlib import Path
from collections import defaultdict
import csv
import json

from slow_rules import (
    HERE,
    PLAN,
    DAYS,
    FIRST,
    BOTH,
    CASES,
    NAMES,
    CF,
    PP,
    CU,
    START,
    SPECS,
    EXITS,
    ANCHOR,
    publish,
    read,
    require,
    src,
)
from slow_book import build, schedule, run, measured, PRODUCT, BENCH
from slow_eval import PERIOD, CASH, SUMMARY
from slow_select import SEAL
from slow_audit import OUT as AUDIT, DISCOUNT
from slow_funnel import STEPS, REGIMES
from slow_windows import SUMMARY_WINDOWS, DATE_TESTS, PAIR
from slow_compare import OUT as COMPARISON, PLACEMENT
from slow_blocks import BLOCKS
from slow_overlap import OUT as OVERLAP, ORDERS as SHARED_ORDERS
from slow_intraday import risk_record
from next_output import (
    ticket_index,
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
    code = info["rule"]
    spec = SPECS[code]
    cotton = spec["p"] == CF
    age = (5 if cotton else 12) if kind == "shorter" else EXITS[spec["style"]]["age"]
    width = "1 倍" if cotton else "1.25 倍"
    rate = "同一规则每隔至少 10 个交易日提交一次。" if cotton else "每周只取同一规则第一次信号，只做多。"
    prefix = {"hypothesis": "", "shorter": "短持有 · ", "unfiltered": "不限频 · ", "overlay": "同仓 · "}[kind]
    if kind == "unfiltered":
        rate = "不限制信号间隔，每个交易日最多一次。"
    note = (
        " 与 " + info["reference"] + " 共享一个仓位，按判断时间排序，同时判断原策略优先。原策略沿用自身持仓规则。"
        if kind == "overlay"
        else ""
    )
    return dict(
        title=prefix + spec["title"],
        style="波段" if cotton else "多头趋势",
        desc=spec["desc"]
        + rate
        + "10:00 判断，10:30 尝试开仓。止损距离取 "
        + width
        + "日 ATR14，日末按最有利收盘价跟踪两倍初始风险，最迟于第 "
        + str(age)
        + " 个后续交易日开盘平仓。"
        + note,
        age=age,
    )


def period(agendas, k, y, c, m, tables, intern):
    journal = []
    b = run(agendas, k, c, y, journal=journal, check=True)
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
    intraday = risk_record(b, m)
    tables["intraday"].append({**tags, **intraday})
    return dict(
        intraday=intraday,
        annual=annual,
        orders=orders,
        rejected=rejects,
        checks=m["margin_test"],
        flow=m["flow"],
        net=[[i + FIRST[y], v] for i, v in enumerate(b.net) if v],
    )


def attribution(audit):
    return {
        y: {
            c: dict(
                rows["metrics"],
                duration=rows["duration"],
                missed={f: v for f, v in rows["omission"].items() if f != "series"},
                sensitivity={f: v for f, v in rows["concentration"].items() if f not in ("halves", "annual")},
            )
            for c, rows in z.items()
        }
        for y, z in audit.items()
    }


def read_rows(path):
    def value(v):
        if not v:
            return None
        if v.isdecimal() or (v.startswith("-") and v[1:].isdecimal()):
            return int(v)
        return v

    with path.open(encoding="utf-8-sig", newline="") as f:
        return [{k: value(v) for k, v in a.items()} for a in csv.DictReader(f)]


def source_data():
    ref = read(SUMMARY)
    a = ref["accounts"]
    for k, v in a.items():
        v.update(heading(k, v))
    tests = read_rows(DATE_TESTS)
    windows = read_rows(PAIR)
    require(len(tests) == 1768 and len(windows) == 294, "SIZES")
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
            (k for k in SPECS if PRODUCT[k] == p),
            key=lambda k: (not a[k]["screened"], -a[k]["baseline"]["2021"]["stress"]["net"], k),
        )
        for p in (CF, PP)
    }
    return dict(
        summary=ref,
        metrics=read(CASH)["accounts"],
        rolling=read(SUMMARY_WINDOWS),
        audit=read(AUDIT),
        nomination=read(SEAL)["rules"],
        venues=venue_data(),
        picks={**best, CU: "C05"},
        placement=read(PLACEMENT),
        overlap=read(OVERLAP),
        pooled=read_rows(SHARED_ORDERS),
        comparisons=pairs,
        years=tests,
        funnel=read_rows(STEPS),
        regimes=read_rows(REGIMES),
        cotton=read_rows(DISCOUNT),
        labels=dict(
            why=WHY,
            scenarios=LABEL,
            reasons={**REASONS, "shield": "14:30 保护退出", "calendar": "周五退出"},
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
        regimes=data["regimes"],
        overlap={
            q: v if p == q else {"shared": v["shared"]} for q, v in data["overlap"].items() if p in (PORTFOLIO, q)
        },
        pooled=[r for r in data["pooled"] if r["product"] == p],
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


def show(check=False, out=HERE):
    shell = (HERE / "slow.html.in").read_text()
    js = (HERE / "slow.js.in").read_text()
    for p in (PORTFOLIO, *GROUP):
        body = read(out / filename(p))
        dest = "compare.html" if p == PORTFOLIO else "products/" + p + "-report.html"
        title = "波段与长趋势研究" if p == PORTFOLIO else NAMES[p] + "持仓策略复核"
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
