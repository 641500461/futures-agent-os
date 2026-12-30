"""Rebook fixed controls, hypotheses and explanatory one-seat contrasts on the same transaction costs."""

from __future__ import annotations

import argparse
from collections import Counter
from hp_rules import (
    PREV,
    HERE,
    PLAN,
    ANCHOR,
    CASES,
    BOTH,
    HOG,
    Y,
    MIRROR,
    OLD as ORIGINALS,
    require,
    read,
    publish,
    src,
)
from hp_book import build, schedule, run, OVERLAY, TRIAL, BENCH, PRODUCT, LAG, measured
from hp_select import SEAL, select
from next_eval import add_diagnostics, later, levels, YEARS
from quality_eval import evaluate_gate, readback
from balance_eval import synchronized, TESTS as BOOTSTRAP
from comp_contribution import booked, identity
from quality_book import operate as legacy
from next_book import ORIGINAL
from reg_rules import STARTS

PERIOD = {2021: "metrics", 2023: "recent", 2025: "late"}
STATS = PLAN["design"]["statistics"]
NOMINAL = STATS["accounts"]
DIFF = STATS["differences"]
CASH = HERE / "accounts.json.gz"
SUMMARY = HERE / "overview-result.json"
require(
    list(YEARS) == list(PERIOD) == PLAN["design"]["starts"]
    and NOMINAL >= 5000 + len(BENCH) * 4
    and DIFF >= 6000 + (90 + len(OVERLAY)) * 4
    and [BOOTSTRAP["widths"], BOOTSTRAP["draws"], 10000] == [STATS["widths"], STATS["draws"], STATS["wider"]],
    "SAMPLER",
)


def sample(paths, family, pace):
    """Same seeded bootstrap; 6,000 and 7,000 families, plus an extreme 10,000 sensitivity."""
    size = len(next(iter(paths.values())))
    require(size in (1446, 961) and all(len(v) == size for v in paths.values()), "ALIGN")
    cache = {}
    selected = {k: cache.setdefault(tuple(v), len(cache)) for k, v in paths.items() if sum(v) > 0}
    unique = {n: day for day, n in cache.items()}
    groups = [synchronized(unique, width, STATS["draws"], family, 10000, pace=pace) for width in STATS["widths"]]
    return {k: [g[selected[k]] for g in groups] if k in selected else [] for k in paths}


def previous():
    accounts = read(PREV / "accounts.json.gz")["accounts"]
    return accounts


def reference(t, refs, k, c, y, b, m):
    if k == "original":
        older = legacy(t.original, ORIGINAL, c, y)
        require(b.orders == older.orders and b.net == older.net and b.cash == older.cash, "REFERENCE_BOOK")
        require(list(map(identity, booked(b, Y))) == list(map(identity, booked(older, Y))), "OIL_UNCHANGED")
        hs = booked(b, HOG)
        require(list(map(identity, hs)) == list(map(identity, booked(older, HOG))), "HOG_UNCHANGED")
        m["hs"] = dict(count=len(hs), net=sum(o.priced.net for o in hs), identical=True)
    original = refs[k][PERIOD[y]][c]
    require(readback(m) == {key: original[key] for key in m}, "ANCHOR_" + k)


def classify(k):
    if k in TRIAL:
        return "hypothesis"
    if k in ORIGINALS:
        return "anchor"
    if k in OVERLAY.values():
        return "overlay"
    raise ValueError("UNKNOWN_ACCOUNT")


def origin(k):
    return k.split("+")[-1]


def summary(funds, early, counts):
    rows = {}
    for k, v in funds.items():
        main = v["metrics"]
        check = later(v["late"])
        gate = evaluate_gate(v)
        nominated = k in early["names"]
        current = k in TRIAL
        source = origin(k)
        p = PRODUCT.get(source)
        rows[k] = dict(
            kind=classify(k),
            product=p,
            rule=source,
            reference=ANCHOR.get(p),
            candidates=counts[k],
            baseline={str(y): {c: levels(v[label][c]) for c in BOTH} for y, label in PERIOD.items()},
            stress_delay={c: main[c]["net"] for c in LAG},
            bounds=v["bounds"],
            recent_bounds=v["recent_bounds"],
            gate=gate,
            screened=nominated,
            early_failures=early["rules"][k]["failed"] if current else None,
            later_failures=check,
            qualified=bool(nominated and not check and gate["full"]),
        )
    return dict(
        decision="pure_script",
        existing_replays=list(MIRROR),
        units="fen",
        funds=PLAN["funds"],
        dates=PLAN["dates"],
        selected=early["names"],
        qualified=[k for k in TRIAL if rows[k]["qualified"]],
        promotion_eligible=False,
        tests={**STATS, "wider_sensitivity": 10000},
        accounts=rows,
    )


def panel(t, agendas, refs, y, pace, keys=BENCH):
    out = {}
    series = {}
    totals = Counter()
    for k in keys:
        entries = out[k] = {}
        for case in CASES:
            audit = case in (*BOTH, "combined")
            b = run(agendas, k, case, y, check=audit)
            m = entries[case] = measured(b)
            if audit:
                totals.update(replicas=1, replica_fills=len(b.orders))
            if case in BOTH:
                series[k, case] = b.net
                m.update(add_diagnostics(agendas[k, False], b, y, case))
            if k in (*ORIGINALS, *MIRROR):
                reference(t, refs, k, case, y, b, m)
                totals.update(controls=1)
            totals.update(accounts=1, fills=len(b.orders))
        if pace:
            pace.pace()
    require(len(series) == len(keys) * 2, "JOURNALS")
    return out, series, totals


def evaluate(check=False):
    early = read(SEAL)
    require(early == select(build(prefix=True)), "NOMINATIONS")
    t = build()
    counts = {k: len(t.groups[k]) for k in BENCH}
    a = schedule(t)
    refs = previous()
    proof = {}
    full = {k: {} for k in BENCH}
    pace = src.Pacer()
    for year, label in PERIOD.items():
        books, series, num = panel(t, a, refs, year, pace)
        proof[str(year)] = num
        print("Reconciled", year, dict(num), flush=True)
        bounds = sample(series, NOMINAL, pace) if year in STARTS else None
        for k, items in books.items():
            full[k][label] = items
            if bounds:
                full[k]["bounds" if year == 2021 else "recent_bounds"] = {c: bounds[k, c] for c in BOTH}
    report = summary(full, early, counts)
    publish(CASH, dict(accounts=full, proof=proof), check)
    publish(SUMMARY, report, check)
    print("Prescreened", report["selected"], "pass", report["qualified"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
