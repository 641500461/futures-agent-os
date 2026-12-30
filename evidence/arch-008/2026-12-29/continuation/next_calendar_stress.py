"""Run all three calendar diagnostics through the same performance tests after seeing the initial comparison."""

from __future__ import annotations
import argparse
from next_rules import HERE, BOTH, DAYS, FIRST, CASES, STARTS, require, read, publish, src
from next_book import build, operate, measured, ONE, LAG, view
from next_eval import YEARS, NOMINAL, DIFF, CASH, later, add_diagnostics
from next_select import history, screen
from next_windows import RESULT, COUNT, restarted, SCENARIOS, summarize
from next_increment import aligned, paired
from next_closing import CODES, archive, calendars, OUT as REF
from next_audit import missed
from quality_eval import evaluate_gate
from balance_eval import sample
from protect_labels import content
from next_overlap import stamp

OUT = HERE / "calendar-stress.json.gz"
PANEL = HERE / "calendar-summary.json"
TABLE = HERE / "calendar-cases.csv"
ORDERS = HERE / "calendar-orders.csv"


def initialize():
    t = build()
    views, _ = calendars(t, archive())
    deferred = {}
    for k, w in views.items():
        t.groups[k] = list(w.slots)
        if k in CODES:
            for e in w.slots:
                g = t.paths[e.key]
                t.delayed[e.key] = {**g, "base": g["delay"]}
        deferred[k] = view(t, events=w.slots, delay=True)
    return t, views, deferred


def path_check(w, reference, pace):
    values = {case: [] for case in SCENARIOS}
    marks = {c: [] for c in BOTH}
    for i in range(COUNT):
        pay, normal, stress = restarted(w, ONE, i)
        for c, p in pay.items():
            values[c].append(p)
        marks["base"].append(normal)
        marks["stress"].append(stress)
        if i % 120 == 0:
            pace.pace()
    summary = {}
    for year in YEARS:
        start = FIRST[year]
        row = summary[str(year)] = {}
        for c, u in values.items():
            v = row[c] = summarize(u, start, reference["series"][c])
            if c in BOTH:
                v["paired"] = paired(reference["ledger"][c][start:], marks[c][start:])
    return dict(series=values, ledger=marks), summary


def one_ticket(k, c, b):
    for o in b.orders:
        yield dict(
            policy=k,
            cost=c,
            day=DAYS[o.signal.i],
            contract=o.signal.month,
            side=o.side,
            start=stamp(o.leg.start),
            close=stamp(o.leg.end),
            reason=o.leg.reason,
            nights=o.end - o.begin,
            quantity=o.quantity,
            gross=sum(row[0] for row in o.leg.marks),
            fee=o.priced.fee_in + o.priced.fee_out,
            slip=o.priced.slip_in + o.priced.slip_out,
            net=o.priced.net,
            planned=o.risk,
            budget=o.cap,
            over_plan=int(-o.priced.net > o.risk),
            over_cap=int(-o.priced.net > o.cap),
        )


def examine(w, b, c, y):
    m = measured(b)
    details = {}
    if c in BOTH:
        m.update(add_diagnostics(w, b, y, c))
        omission = missed(w, b, c, y)
        details = omission.pop("series")
        m["omission"] = omission
    return m, details


def compute(t, views, deferred, previous, pace):
    all_data = {k: {} for k in CODES}
    cases = []
    tickets = []
    marginal = {}
    c05 = read(CASH)["accounts"]["C05"]
    for year, label, field in ((2021, "metrics", "bounds"), (2023, "recent", "recent_bounds"), (2025, "late", None)):
        levels = {}
        deltas = {}
        anchors = {c: operate(views["C05"], c, year) for c in BOTH}
        for k in CODES:
            entry = all_data[k][label] = {}
            monthly = all_data[k][label + "_effects"] = {}
            for c in CASES:
                w = deferred[k] if c == "supp_delay" else views[k]
                b = operate(w, c, year, check=c in (*BOTH, "combined"))
                m, series = examine(w, b, c, year)
                entry[c] = m
                if c in (*BOTH, *LAG):
                    old = previous[str(year)][c][k]
                    require(
                        all(old[u] == m[u] for u in ("net", "dd", "trades", "annual", "ex1", "ex3")), "CALENDAR_TIE"
                    )
                cases.append(
                    dict(
                        policy=k,
                        year=year,
                        case=c,
                        **{a: m[a] for a in ("trades", "net", "dd", "ex3", "breach", "safe")},
                    )
                )
                if c in BOTH:
                    require(c05[label][c]["net"] == sum(anchors[c].net), "ANCHOR")
                    mstats, months = aligned(anchors[c], b)
                    monthly[c] = dict(mstats, dates=months)
                    marginal[k, str(year), c] = series
                    levels[k, c] = b.net
                    deltas[k, c] = [new - old for old, new in zip(anchors[c].net, b.net, strict=True)]
                    if year == 2021:
                        tickets.extend(one_ticket(k, c, b))
            pace.pace()
        if year in STARTS:
            absolute = sample(levels, NOMINAL, pace)
            changes = sample(deltas, DIFF, pace)
            for k in CODES:
                all_data[k][field] = {c: absolute[k, c] for c in BOTH}
                for c in BOTH:
                    all_data[k][label + "_effects"][c]["interval"] = changes[k, c]
        print("Diagnostic cases", year, len(cases), flush=True)
    for k, v in all_data.items():
        v["gate"] = evaluate_gate(v)
        v["later"] = later(v["late"])
        v["early"] = screen(history(t, k, 2021, 2023), history(t, k, 2024, 2024))
        v["omit_paths"] = {str(y): {c: marginal[k, str(y), c] for c in BOTH} for y in YEARS}
    return all_data, cases, tickets


def concise(data):
    ans = {}
    for k, rec in data.items():
        row = ans[k] = dict(early=rec["early"], late=rec["later"], full=rec["gate"]["failed"], starts={})
        for y, label, bounds in ((2021, "metrics", "bounds"), (2023, "recent", "recent_bounds"), (2025, "late", None)):
            starts = row["starts"][str(y)] = {}
            for c in BOTH:
                m = rec[label][c]
                z = rec["rolling"][str(y)][c]
                j = rec[label + "_effects"][c]
                starts[c] = dict(
                    positive=z["positive"],
                    median=z["median"],
                    n=z["n"],
                    both=z["paired"]["both"],
                    gains=z["paired"]["better"],
                    worse=z["paired"]["worse"],
                    missed=m["omission"]["worst"],
                    three=m["omission"]["without_three"],
                    dd_pct=m["dd_pct"],
                    winrate=m["winrate"],
                    pf=m["factor"],
                    pct=m["pct"],
                    delta=j["delta"],
                    without_best_month=j["except_best"],
                    stress_delay=[rec[label][q]["net"] for q in LAG],
                    adjusted=[u["corrected"] for u in rec[bounds][c]] if bounds else [],
                )
    return ans


def evaluate(check=False):
    pace = src.Pacer()
    t, v, d = initialize()
    previous = read(REF)["accounts"]
    ref = read(RESULT)["C05"]
    data, cases, tickets = compute(t, v, d, previous, pace)
    for k in CODES:
        data[k]["windows"], data[k]["rolling"] = path_check(v[k], ref, pace)
        print("Windows", k, COUNT, flush=True)
    payload = dict(descriptive=True, promotion_eligible=False, accounts=data)
    publish(OUT, payload, check)
    publish(PANEL, concise(data), check)
    publish(TABLE, content(cases), check)
    publish(ORDERS, content(tickets), check)
    print("Further stress checks", len(cases), "orders", len(tickets))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
