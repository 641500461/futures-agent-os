"""Descriptive calendar-year and omitted-year replays. This module never selects a rule."""

from __future__ import annotations
import argparse
from next_rules import PLAN, SPECS, BOTH, CU, DAYS, HERE, YEARS, read, require, src, publish
from next_book import view, operate
from next_closing import report, CODES
from next_calendar_stress import initialize, OUT as DIAGNOSTIC
from next_compare import OUT as PRODUCT
from next_eval import SUMMARY
from protect_labels import content

OUT = HERE / "year-checks.csv"


def troughs(days, net):
    """First maximum end-of-day decline and first recovery, measured from the last high."""
    high = value = dd = 0
    top = start = low = "initial"
    recovered = ""
    for day, x in zip(days, net, strict=True):
        value += x
        if value >= high:
            top, high = day, value
            if dd and not recovered:
                recovered = day
        elif high - value > dd:
            dd = high - value
            start, low, recovered = top, day, ""
    return dict(dd=dd, peak=start if dd else "", trough=low if dd else "", recovered=recovered)


def definitions(t, calendars):
    for code in PLAN["anchors"].values():
        yield code, code, view(t, [code])
    for k, spec in SPECS.items():
        ref = PLAN["anchors"][spec["p"]]
        # Copper changes one entry or exit condition. CF and PP also get a one-seat pair.
        yield k, ref, view(t, [k])
        if spec["p"] != CU:
            yield ref + "+" + k, ref, view(t, [ref, k])
    for k in CODES:
        yield "audit-" + k, "C05", calendars[k]


def subsets(t, slots):
    yield "all", "", slots, {}
    for y in YEARS:
        yield "only", str(y), slots, dict(year=y, last=y)
        kept = [s for s in slots.slots if DAYS[s.i][:4] != str(y)]
        yield "skip", str(y), view(t, events=kept), {}


def summarize(b, scope, year):
    m = report(b)
    dates = [(d, v) for d, v in zip(b.days, b.net, strict=True) if scope != "skip" or d[:4] != year]
    times = [d for d, _ in dates]
    stats = troughs(times, [v for _, v in dates])
    require(stats["dd"] == m["dd"] and sum(v for _, v in dates) == m["net"], "DRAWDOWN")
    if scope == "skip":
        require(m["counts"][year] == m["annual"][year] == 0, "SKIPPED_YEAR")
    if scope == "only":
        require(set(m["annual"]) == {year}, "SINGLE_YEAR")
    covered = set()
    for o in b.orders:
        require(b.days[o.begin][:4] == b.days[o.end][:4], "YEAR_END")
        covered.update(range(o.begin, o.end + 1))
    require(len(covered) == m["trades"] + m["nights"], "SINGLE_SEAT")
    return dict(
        sessions=len(times),
        exposed_sessions=len(covered),
        **{k: m[k] for k in ("trades", "nights", "gross", "fee", "slip", "net", "ex3", "safe")},
        **stats,
    )


def reference_sets():
    main = read(SUMMARY)["accounts"]
    pairs = read(PRODUCT)["details"]
    extra = read(DIAGNOSTIC)["accounts"]

    def prior(code, c):
        if code.startswith("audit-"):
            return extra[code[-1]]["metrics"][c]
        if "+" in code:
            return pairs[code.split("+")[1]]["2021"][c]["after"]
        return main[code]["baseline"]["2021"][c]

    return prior


def evaluate(check=False):
    t, calendars, _ = initialize()
    match = reference_sets()
    pace = src.Pacer()
    rows = {}
    for code, ref, w in definitions(t, calendars):
        for kind, year, q, options in subsets(t, w):
            for c in BOTH:
                b = operate(q, c, check=True, **options)
                m = summarize(b, kind, year)
                if kind == "all":
                    old = match(code, c)
                    require(all(old[k] == m[k] for k in ("trades", "net", "gross", "fee", "slip", "dd")), "PUBLISHED")
                same_period = rows.get((ref, kind, year, c), m if code == ref else None)
                require(same_period is not None, "ANCHOR")
                rows[code, kind, year, c] = dict(
                    account=code,
                    anchor=ref,
                    cost=c,
                    period=kind,
                    year=year,
                    **m,
                    delta_net=m["net"] - same_period["net"],
                    delta_dd=m["dd"] - same_period["dd"],
                    delta_nights=m["nights"] - same_period["nights"],
                )
        pace.pace()
    require(len(rows) == 46 * (1 + 2 * len(YEARS)) * len(BOTH), "YEAR_CASES")
    publish(OUT, content(list(rows.values())), check)
    print("Reconciled", len(rows), "full, single-year and omitted-year accounts")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
