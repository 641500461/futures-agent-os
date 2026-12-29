"""Only pre-2025 nominees may enter these counterfactual books. Never reprioritize in hindsight."""

from __future__ import annotations
import argparse
from collections import Counter
from solo_rules import STARTS, FIRST, HERE, BOTH, SPECS, CORE, read, publish, require, src
from solo_book import ORIGINAL, LAG, build, view, operate, measured
from solo_eval import YEARS, POOL, SUMMARY, RANK, DIFF, NOMINAL, schedule, run
from solo_select import SEAL
from comp_contribution import unchanged
from protect_eval import aligned
from balance_eval import sample
from quality_contrast import robust

OUT = HERE / "placement.json"


def obstruction(b, journal):
    """The inherited seat stays occupied through its exit date, even after an early close."""
    occupied = set()
    for t in b.orders:
        occupied.update(range(t.signal.i + 1, t.signal.i + t.end - t.begin + 1))
    reserved = {}
    for s, _, _, _, qty, *_ in journal:
        if qty:
            reserved[s.i] = min(s.cut, reserved.get(s.i, s.cut))
    return occupied, reserved


def available(slots, occupied, reserved, lo):
    accept = []
    counts = Counter()
    for s in slots:
        if s.i < lo:
            continue
        if s.i in occupied:
            counts["held"] += 1
        elif reserved.get(s.i, 1440) <= s.cut:
            counts["earlier_or_equal"] += 1
        else:
            counts["free"] += 1
            accept.append(s)
    return accept, dict(counts)


def isolate(t, a, k, year, case):
    journal = []
    original = CORE[SPECS[k]["p"]]
    b = run(a, original, case, year, journal=journal)
    room, numbers = available(t.groups[k], *obstruction(b, journal), FIRST[year])
    w = view(t, events=room)
    test = operate(w, case, year, check=case in BOTH)
    require(test.signals == len(room), "RESIDUAL")
    return test, numbers


def contrast(t, a, k, year, case):
    shadow, flow = isolate(t, a, k, year, case)
    anchor = run(a, POOL, case, year)
    changed = operate(view(t, [k], include=True), case, year, mode=ORIGINAL, check=case in BOTH)
    hog = unchanged(anchor, changed)
    extra = [o for o in changed.orders if o.signal.k == k]
    direct = sum(o.priced.net for o in extra)
    diff, net = aligned(anchor, changed)
    displaced = sum(o.priced.net for o in changed.orders if o.signal.k != k) - sum(o.priced.net for o in anchor.orders)
    require(direct + displaced == diff["delta"] == diff["gross"] - diff["costs"], "ATTRIBUTION")
    m = measured(shadow)
    out = dict(
        availability=flow,
        shadow={k: m[k] for k in ("trades", "net", "ex1", "dd", "annual", "safe")},
        direct=dict(trades=len(extra), net=direct, lots=sum(o.quantity for o in extra)),
        rescheduled=displaced,
        delta=diff,
        hog=hog,
        overlay_net=sum(changed.net),
        overlay_dd=changed.metric["dd"],
        safe=measured(changed)["safe"],
    )
    return out, net, shadow.net


def placement(t, a, keys, qualified, pace):
    report = {k: {} for k in keys}
    for y in YEARS:
        diffs = {}
        levels = {}
        for k in keys:
            rows = report[k][str(y)] = {}
            for c in (*BOTH, *LAG):
                row, delta, cash = contrast(t, a, k, y, c)
                rows[c] = row
                if c in BOTH and y in STARTS:
                    diffs[k, c] = delta
                    levels[k, c] = cash
            if pace:
                pace.pace()
        if diffs:
            d = sample(diffs, DIFF, pace)
            sampled = sample(levels, NOMINAL, pace)
            for key in d:
                k, c = key
                report[k][str(y)][c].update(delta_bounds=d[key], shadow_bounds=sampled[key])
    conclusions = {}
    for k, series in report.items():
        ok = dict(standalone=k in qualified, hog=True, shadow=True, funding=True, direct=True, added=True, bounds=True)
        for year, rows in series.items():
            for c, m in rows.items():
                ok["hog"] &= m["hog"]["identical"]
                ok["shadow"] &= m["shadow"]["net"] > 0 and m["shadow"]["ex1"] > 0
                ok["funding"] &= m["shadow"]["safe"] and m["safe"]
                ok["direct"] &= m["direct"]["net"] > 0
                ok["added"] &= m["delta"]["delta"] > 0
                if int(year) in STARTS and c in BOTH:
                    ok["bounds"] &= robust(m["delta_bounds"]) and robust(m["shadow_bounds"])
        conclusions[k] = dict(checks=ok, passes=all(ok.values()))
    return dict(
        eligible=list(keys),
        details=report,
        conclusions=conclusions,
        passed=[k for k, z in conclusions.items() if z["passes"]],
        promotion_eligible=False,
    )


def evaluate(check=False):
    early = read(SEAL)
    report = read(SUMMARY)
    keys = early["names"]
    require(keys == report["selected"] and set(report["qualified"]) <= set(keys), "SCREEN")
    t = build()
    a = schedule(t, read(RANK))
    result = placement(t, a, keys, report["qualified"], src.Pacer())
    publish(OUT, result, check)
    print("Overlay checks", keys, "pass", result["passed"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--verify", action="store_true")
    evaluate(p.parse_args().verify)
