"""Build compact Chinese desktop reports and auditable per-market cash tables."""

from __future__ import annotations
from pathlib import Path
from collections import defaultdict
import argparse
import json

from solo_rules import (
    DAYS,
    HERE,
    START,
    GROUP,
    NAMES,
    CORE,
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
from solo_collect import INDEX
from solo_audit import OUT as AUDIT
from solo_overlap import LEDGER
from solo_book import build, measured
from solo_eval import ROT, SUMMARY, CASH, RANK, POOL, PRODUCT, schedule, run
from solo_select import SEAL
from solo_windows import SUMMARY_WINDOWS
from solo_placement import OUT as PLACEMENT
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
    if k in ROT:
        n = ROT[k][1]
        return dict(
            title="逐年选择 · " + ("第一名" if n == 1 else "前三名共仓"),
            style="逐年复选",
            desc="只使用前一年末之前已完成的历史。2023 年起每年选择最多 "
            + str(n)
            + " 条符合条件的规则，按可见时间和风险竞争一个仓位，无合格规则则空仓。",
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
        title={"C08": "尾盘减仓反转", "F06": "增仓与突破", "P09": "月差走弱隔夜空"}.get(k, r["title"]),
        style=e["label"],
        desc=r["desc"] + "。",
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
    return {p: old[p] for p in GROUP}


def ticket_index(w, b, c, tags, tables, intern):
    order_refs = []
    for o in b.orders:
        t = detail_ticket(w, o, c)
        t["date"] = DAYS[t["i"]]
        t["carry"] = getattr(o.leg, "carry", [])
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
        labels=dict(why=WHY, scenarios=LABEL, reasons=REASONS, failed=FAILURES, early=EARLY, late=LATE),
        plan=read(HERE / "report-plan.json"),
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


def panel(p, data, agendas, tables, pace):
    individual = p != PORTFOLIO
    names = (*BY_PRODUCT[p], *(k for k, (market, n) in ROT.items() if market == p), CORE[p]) if individual else (POOL,)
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
            selection=ref["rotation"].get(k),
            attribution=attribution(data["audit"][k]) if k in PRODUCT else None,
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
    return dict(
        page=p,
        days=DAYS,
        labels=data["labels"],
        picks=data["picks"],
        venues=data["venues"],
        summary=ref,
        placement=data["placement"],
        displacement=data["displacement"],
        records=records,
        tickets=[json.loads(v) for v in intern],
        currency="fen",
        decision="pure_script",
        source=PLAN["inputs"],
        promotion_eligible=False,
    )


def filename(p):
    return "portfolio-result.json" if p == PORTFOLIO else "products/" + p + "-result.json"


def save(check=False, out=HERE):
    t = build()
    a = schedule(t, read(RANK))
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
    shell = (HERE / "solo.html.in").read_text()
    js = (HERE / "solo.js.in").read_text()
    for p in (PORTFOLIO, *GROUP):
        body = read(out / filename(p))
        dest = "compare.html" if p == PORTFOLIO else "products/" + p + "-report.html"
        title = "三个品种的独立回测" if p == PORTFOLIO else NAMES[p] + "独立回测"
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
