"""Standalone portfolio and individual reports. Rendered amounts can be reconciled from actual trade paths."""

from __future__ import annotations

import argparse
from itertools import accumulate

from protect_rules import HERE, RUNTIME, DAYS, PLAN, NAMES, PRODUCTS, prior, src, old, market, read, publish, require
from protect_book import SPECS, POOLS, FIVE, SCENARIOS, featured, operate, summary, panel
from protect_source import INDEX
from protect_eval import RESULT, STARTS, BOTH, FAMILIES
from protect_diagnostics import OUTPUT, gap_parts
from protect_labels import LABELS, FLOW, EXITED, CASES, FAIL, ROLES, title, budget, describe, overview, low
from rotation_report import Records
from focus_report import pack, page
from cashbook import price

TEMPLATE = HERE / "protect.html.in"
FIELDS = (
    "first last n signals held flow trades wins winrate factor gross net fee slip pct best worst dd dd_pct trough "
    "breach gaps over_cap intraday_over overnight_trades overnights exposed ties thin long_net short_net ex3 "
    "after_year after_both best_year counts annual rolling active_dates concurrent_dates peak_slots peak_risk "
    "peak_reserve peak_margin_bound margin_days entry_cohorts cohort_over worst_cohort"
).split()


def compact(b):
    return [low(b, key) for key in ("low", "corrected", "joint")]


def trace(x, t, i):
    p = t.products[0]
    s = x.signals[p][i][t.key]
    leg = t.leg
    require(leg.start == market.minute(DAYS[i], old.entry(s["cut"])) and s["side"] == t.side, "POST_SIGNAL")
    require(
        leg.through == DAYS[i + t.end - t.begin] and len(leg.marks) == len(leg.trace) == t.end - t.begin + 1,
        "END_OF_TRADE",
    )
    points = []
    cash = accumulate(sum(m) for m in leg.marks)
    for (lo, v, hi, u, last), close in zip(leg.trace, cash, strict=True):
        require(leg.start <= min(lo, hi) <= max(lo, hi) <= last <= leg.end and v <= close <= u, "MARK_RANGE")
        points.append([lo, v, hi, u, last, close])
    require(points[-1][4] == leg.end and points[-1][5] == sum(sum(v) for v in leg.marks), "END_MARK")
    costs = {}
    for c in BOTH:
        px = price(leg, c)
        costs[c] = [px.fee_in, px.fee_out, px.slip_in, px.slip_out]
        require(px.net == points[-1][-1] - sum(costs[c]), "COSTED_MARKS")
    return dict(
        symbol=p,
        contract=t.months[0],
        day=i,
        cut=s["cut"],
        start=leg.start,
        end=leg.end,
        side=t.side,
        branch=ROLES[s["branch"]],
        distance=s["distance"],
        band=s["entry_band"],
        friction=s["friction"],
        r=leg.r,
        reward=leg.reward,
        gap95=s["gap95"],
        carry=gap_parts(t),
        risk=t.risk,
        reserve=t.reserve,
        reason=EXITED[leg.reason],
        gap=leg.gap,
        tie=leg.tie,
        trace=points,
        checks=[
            [stamp, value, EXITED[code] if code else "继续持有", room[0] if room else None]
            for stamp, value, code, *room in getattr(leg, "checks", [])
        ],
        costs=costs,
    )


def view(x, spec, records, v, year, c, diag):
    b = operate(x, spec, c, first=year)
    recent = year == 2023
    metrics = v["recent" if recent else "metrics"]
    m = metrics[c]
    require(summary(b, True) == m, "REPORT_VIEW")
    first = len(DAYS) - len(b.days)
    fills = []
    for t in b.orders:
        info = trace(x, t, first + t.begin)
        require(t.priced.net == info["trace"][-1][-1] - sum(info["costs"][c]), "TRACE_CASH")
        fills.append([records.add(info), t.key, t.cap, t.before, t.priced.net])
    require(len(fills) == m["trades"] and sum(f[-1] for f in fills) == m["net"], "REPORT_NET")
    scenarios = {
        k: [metrics[k][z] for z in ("net", "trades", "breach", "dd", "cohort_over", "fee", "slip")] for k in SCENARIOS
    }
    return dict(
        **{k: m[k] for k in FIELDS},
        start=first,
        fills=fills,
        cases=scenarios,
        diag=diag,
        bounds=compact(v["recent_bounds" if recent else "bounds"][c]),
    )


def product(p, x, results, audit, pace):
    order = [name for group, name in SPECS if p == group]
    records = Records()
    views = {}
    for name in order:
        spec = SPECS[p, name]
        v = results["accounts"][p][name]
        periods = {}
        for year in STARTS:
            for c in BOTH:
                diagnostics = audit[str(year)][p][name][c]
                periods[str(year) + "_" + c] = view(x, spec, records, v, year, c, diagnostics)
        g = v["gate"]
        views[name] = dict(
            name=title(p, name),
            limit=budget(p, name),
            definition=describe(p, name),
            rules=spec.rules,
            slots=spec.slots,
            opposite=spec.opposite,
            tier=spec.tier,
            economic=g["cost_and_tail"],
            full=g["full"],
            failed=[FAIL[k] for k in g["failed"]],
            periods=periods,
        )
        if pace:
            pace.pace()
    contrasts = {
        str(y): {
            n: {c: [a["delta"], a["gross"], a["costs"], a["dd"], *compact(a["bounds"])] for c, a in values.items()}
            for n, values in results["contrasts"][str(y)].get(p, {}).items()
        }
        for y in STARTS
    }
    return dict(order=order, ledger=records.entries, views=views, primary=featured(p), contrasts=contrasts)


def produce():
    x = panel()
    results, audit = read(RESULT), read(OUTPUT)
    coverage = read(INDEX)["coverage"]
    groups = [*PRODUCTS, *POOLS]
    pace = src.Pacer()
    panels = {p: product(p, x, results, audit, pace) for p in groups}
    market_info = overview()
    for p, v in market_info.items():
        v.update(coverage=coverage[p])
    return dict(
        mode="pure_script",
        promotion=False,
        money="integer fen",
        authority="research_only",
        schedule_change=False,
        first=PLAN["first"],
        last=PLAN["last"],
        days=DAYS,
        funds=prior.START,
        groups=groups,
        names=LABELS,
        labels=CASES,
        flow=FLOW,
        families=FAMILIES,
        market=market_info,
        data=panels,
    )


def payload(body, p):
    if p:
        return dict(
            **{k: v for k, v in body.items() if k not in ("groups", "data", "market")},
            default=p,
            groups=[p],
            market={p: body["market"][p]},
            data={p: body["data"][p]},
        )
    return {**body, "default": FIVE}


def run(check=False, preview=False):
    root = RUNTIME / "html" if preview else HERE
    template = TEMPLATE.read_text(encoding="utf-8")
    body = produce()
    for p in [*PRODUCTS, None]:
        folder = root / "products" if p else root
        title = (NAMES[p] + "策略复核") if p else "五品种组合与退出策略"
        dest = folder / (p + "-report.html" if p else "report.html")
        data = payload(body, p)
        page(template, dest, title, data, check)
        publish(folder / ((p or "overview") + "-result.json"), (pack(data) + "\n").encode("utf-8"), check)
        print(
            dest.name,
            len(data["data"]),
            sum(len(z["ledger"]) for z in data["data"].values()),
            "distinct fills",
            flush=True,
        )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--preview", action="store_true")
    cfg = ap.parse_args()
    run(cfg.check, cfg.preview)
