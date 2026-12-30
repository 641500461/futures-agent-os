"""Per-rule after-cost evidence, chronological rotation controls and synchronized block bounds."""

from __future__ import annotations
from collections import Counter
import argparse
from solo_rules import (
    GROUP,
    CORE,
    FIRST,
    DAYS,
    CASES,
    BOTH,
    TESTS,
    STARTS,
    HOG,
    SPECS,
    HERE,
    PLAN,
    prior,
    read,
    publish,
    require,
    src,
)
from solo_book import build, view, operate, measured, ONE, ORIGINAL, LAG
from solo_select import SEAL, rotation
from balance_eval import sample, TESTS as SAMPLER
from quality_eval import evaluate_gate, readback
from quality_reference import replay
from comp_contribution import identity, booked
from quality_book import operate as original_book, measure
from protect_eval import healthy

CASH = HERE / "accounts.json.gz"
RANK = HERE / "rotation.json.gz"
SUMMARY = HERE / "overview-result.json"
SOURCES = HERE / "sources.json"
NOMINAL = TESTS["account_family"]
DIFF = TESTS["difference_family"]
YEARS = (2021, 2023, 2025)
CONTROL = {CORE[p]: p for p in GROUP}
POOL = "original"
ROT = {pfx + str(n): (p, n) for pfx, p in zip(("RF", "RC", "RP"), GROUP, strict=True) for n in (1, 3)}
NAMES = (*SPECS, *ROT, *CONTROL, POOL)
MODES = {k: (ORIGINAL if k == POOL else ONE) for k in NAMES}
PRODUCT = {**{k: r["p"] for k, r in SPECS.items()}, **{k: p for k, (p, _) in ROT.items()}, **CONTROL}
require(
    [SAMPLER[k] for k in ("widths", "draws", "wider")] == [TESTS[k] for k in ("widths", "draws", "wide")]
    and len(NAMES) == len(set(NAMES)) == 40
    and PLAN["design"]["starts"] == list(YEARS)
    and NOMINAL >= 1510 + 2 * (len(NAMES) + 3 * len(SPECS))
    and DIFF >= 2506 + 2 * (len(SPECS) + len(ROT) + 3 * len(SPECS)),
    "FAMILIES",
)


def calendars(ranks):
    return {k: {int(y): q["ranking"][p][:n] for y, q in ranks.items()} for k, (p, n) in ROT.items()}


def schedule(t, ranks):
    choices = calendars(ranks)
    accounts = {}
    for k in NAMES:
        for d in (False, True):
            if k == POOL:
                w = view(t, include=True, delay=d)
            elif k in choices:
                w = view(t, calendar=choices[k], delay=d)
            else:
                w = view(t, [k], delay=d)
            require(k == POOL or all(s.p == PRODUCT[k] and s.p != HOG for s in w.slots), "ISOLATION")
            accounts[k, d] = w
    return accounts


def run(accounts, k, c, year=2021, **options):
    return operate(accounts[k, c == "supp_delay"], c, year, mode=MODES[k], **options)


def add_diagnostics(w, b, year, c):
    factors = {}
    for margin in (3, 4):
        path, _, diag = replay(
            w, {y: ORIGINAL if any(s.p == HOG for s in w.slots) else ONE for y in range(year, 2027)}, c, margin=margin
        )
        factors[str(margin * 10)] = dict(net=sum(path), **diag)
    tick = sum((o.signal.tick + o.leg.costs[0][5]) * o.quantity for o in b.orders)
    winner = max((o for o in b.orders if o.priced.net > 0), key=lambda o: o.priced.net, default=None)
    mode = ORIGINAL if any(s.p == HOG for s in w.slots) else ONE
    miss = operate(w, c, year, mode=mode, omit=winner.signal.key) if winner else b
    require(not winner or miss.flow["miss"] == 1, "OMITTED_EXACTLY_ONCE")
    return dict(
        extra_tick_fixed=sum(b.net) - tick,
        tick_pair=tick,
        omit_best=sum(miss.net),
        margin_test=factors,
        afternoon=sum(o.signal.cut == 855 for o in b.orders),
        entry_days=len({o.begin for o in b.orders}),
        peak_one_lot=max((o.signal.reserve for o in b.orders), default=0),
    )


def control(t, refs, k, case, year, b, m):
    mode = ORIGINAL if k == POOL else CONTROL[k] + ".one"
    old = original_book(t.original, mode, case, year)
    require(old.orders == b.orders and old.net == b.net and old.cash == b.cash, "CONTROL_LEDGER")
    if year in STARTS:
        expected = refs[mode]["metrics" if year == 2021 else "recent"][case]
        require(readback(measure(b)) == expected, "CONTROL_SUMMARY")
    if k == POOL:
        hs = booked(b, HOG)
        require(list(map(identity, hs)) == list(map(identity, booked(old, HOG))), "HOG_POSTINGS")
        m["hs"] = {"count": len(hs), "net": sum(o.priced.net for o in hs), "identical": True}


def account_panel(t, a, refs, y, pace):
    data = {}
    series = {}
    totals = Counter()
    for k in NAMES:
        entries = data[k] = {}
        for c in CASES:
            checked = c in (*BOTH, "combined")
            b = run(a, k, c, y, check=checked)
            m = entries[c] = measured(b)
            if checked:
                totals.update(replicas=1, replica_orders=len(b.orders))
            if k in CONTROL or k == POOL:
                control(t, refs, k, c, y, b, m)
                totals.update(controls=1)
            if c in BOTH:
                series[k, c] = b.net
                m.update(add_diagnostics(a[k, False], b, y, c))
            if k in ROT:
                require(all(o.signal.i >= FIRST[2023] for o in b.orders), "TRAIN")
            totals.update(accounts=1, fills=m["trades"])
        if pace:
            pace.pace()
    require(len(series) == len(NAMES) * len(BOTH), "ALL_SERIES")
    print("Reconciled", y, dict(totals), flush=True)
    return data, series, totals


def later(d):
    s = d["stress"]
    flags = dict(
        profit=all(x > 0 for x in s["annual"].values()),
        counts=min(s["counts"].values()) >= 2,
        without_best=s["ex1"] > 0,
        funding=all(healthy(d[c]) and d[c]["safe"] for c in BOTH),
    )
    return [k for k, v in flags.items() if not v]


def levels(d):
    return {
        k: d[k]
        for k in (
            "trades",
            "net",
            "gross",
            "fee",
            "slip",
            "pct",
            "dd",
            "dd_pct",
            "factor",
            "winrate",
            "wins",
            "annual",
            "counts",
            "positive_years",
            "ex1",
            "ex3",
            "breach",
            "exceeded_plan",
            "flow",
            "gaps",
            "thin",
            "ties",
            "exits",
            "peak_margin",
            "peak_risk",
            "peak_reserve",
            "margin_days",
            "after_year",
            "after_both",
            "short_net",
            "long_net",
            "best",
            "worst",
            "safe",
            "extra_tick_fixed",
            "omit_best",
            "tick_pair",
            "overnight_trades",
            "lots",
            "hs",
        )
        if k in d
    }


def summarize(funds, early, ranks):
    out = {}
    for k in NAMES:
        row = funds[k]
        full = row["metrics"]
        late = row["late"]
        gate = evaluate_gate(row)
        checks = later(late)
        called = k in early["names"]
        qualified = called and gate["full"] and not checks
        baseline = {
            str(y): {c: levels(row[u][c]) for c in BOTH}
            for y, u in ((2021, "metrics"), (2023, "recent"), (2025, "late"))
        }
        out[k] = dict(
            product=PRODUCT.get(k),
            kind="new" if k in SPECS else "rotation" if k in ROT else "control",
            baseline=baseline,
            stress_delays={c: full[c]["net"] for c in LAG},
            late_delays={c: late[c]["net"] for c in LAG},
            gate=gate,
            screened=called,
            early_failures=early["rules"][k]["failed"] if k in SPECS else None,
            late_failures=checks,
            qualified=qualified,
            bounds=row["bounds"],
            recent_bounds=row["recent_bounds"],
        )
    return dict(
        coverage=[DAYS[0], DAYS[-1]],
        funds=PLAN["funds"],
        units="fen",
        tests=TESTS,
        selected=early["names"],
        qualified=[k for k in SPECS if out[k]["qualified"]],
        promotion_eligible=False,
        rotation=calendars(ranks),
        accounts=out,
    )


def evaluate(check=False):
    early = read(SEAL)
    t = build(verify=True)
    publish(SOURCES, t.coverage, check)
    refs = read(prior.HERE / "evaluation.json.gz")["accounts"]
    pace = src.Pacer()
    ranks = rotation(t, early, pace)
    publish(RANK, ranks, check)
    accounts = schedule(t, ranks)
    all_rows = {k: {} for k in NAMES}
    proof = {}
    for year, key, bkey in ((2021, "metrics", "bounds"), (2023, "recent", "recent_bounds"), (2025, "late", None)):
        data, series, proof[year] = account_panel(t, accounts, refs, year, pace)
        if bkey:
            bounds = sample(series, NOMINAL, pace)
        for k, entries in data.items():
            all_rows[k][key] = entries
            if bkey:
                all_rows[k][bkey] = {c: bounds[k, c] for c in BOTH}
    publish(CASH, dict(accounts=all_rows, proof=proof), check)
    report = summarize(all_rows, early, ranks)
    publish(SUMMARY, report, check)
    print("Selected", early["names"], "strict", report["qualified"], flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--verify", action="store_true")
    evaluate(p.parse_args().verify)
