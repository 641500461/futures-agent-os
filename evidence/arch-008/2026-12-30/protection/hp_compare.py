"""Separate exits on matched entries from subsequent changes in access to the seat."""

from __future__ import annotations
from dataclasses import replace
import argparse
from hp_rules import HERE, ANCHOR, BOTH, SUPPLEMENT, COPPER, CF_RULES, PP_RULES, FIRST, require, read, publish, src
from hp_book import OVERLAY, PRODUCT, LAG, build, schedule, view, run, operate, measured
from hp_eval import PERIOD, SUMMARY, NOMINAL, DIFF
from next_compare import decompose, robust
from protect_eval import aligned
from hp_eval import sample, STARTS
from next_increment import aligned as by_month
from next_placement import obstruction, available
from quality_book import settle
from protect_labels import content

OUT = HERE / "comparisons.json.gz"
TABLE = HERE / "comparisons.csv"
TRACES = HERE / "changes.csv"
PLACEMENT = HERE / "overlay-checks.json"
COSTS = (*BOTH, *LAG)


def comparisons():
    for k in SUPPLEMENT:
        yield "pair", k, ANCHOR[PRODUCT[k]], OVERLAY[k]
    for k in CF_RULES:
        yield "failure", k, k, k + "X"
    for k in PP_RULES:
        _, root, gate, mode = PP_RULES[k]
        if root != k and root != "union":
            yield "pp_exit" if gate == "none" else "pp_filter", k, root, k
    yield "union3", "P35", "PL3", "P35"
    yield "union5", "P35", "PL5", "P35"
    yield "baseline", "audit-F", "C05", "audit-F"
    for k in COPPER:
        yield "c05", k, "C05", k
        yield "friday", k, "audit-F", k
    for k in ("CPD", "CPQ", "CVA", "CVR"):
        yield "add_friday", k + "F", k, k + "F"
    for k in ("CB1", "CB2", "CB3", "CB4", "CBU"):
        yield "interest", k, "CS5", k
    for k in ("CW1", "CW2", "CW3", "CW4", "CWU"):
        yield "rebound", k, "CS6", k


def timing(w, before, c, early):
    # An equal-entry path comparison is arithmetic only: different holds can overlap in this attribution.
    amounts = []
    for o in before.orders:
        lookup = replace(o.signal, k=early)
        path, cash = settle(w, lookup, c, 1)
        require(o.quantity == 1 and path.start == o.leg.start, "MATCHED_ENTRY")
        amounts.append((o.signal.i, o.leg.end, path.end, cash.net - o.priced.net))
    return dict(
        total=sum(x[3] for x in amounts),
        affected=sum(short_end != long_end for _, short_end, long_end, _ in amounts),
        better=sum(v > 0 for *_, v in amounts),
        worse=sum(v < 0 for *_, v in amounts),
        unchanged=sum(v == 0 for *_, v in amounts),
        trades=amounts,
    )


def shadow(t, a, k, c, y):
    journal = []
    anchor = ANCHOR[PRODUCT[k]]
    b = run(a, anchor, c, y, journal=journal)
    free, flow = available(t.groups[k], *obstruction(b, journal), FIRST[y])
    z = operate(view(t, events=free), c, y, check=c in BOTH)
    require(z.signals == len(free) and sum(flow.values()) == sum(s.i >= FIRST[y] for s in t.groups[k]), "INITIAL_SEAT")
    m = measured(z)
    return dict(flow=flow, **{f: m[f] for f in ("net", "trades", "ex1", "dd", "safe")}), z.net


def compare(t, a, kind, k, old, new, c, y):
    is_pair = kind == "pair"
    before = run(a, old, c, y)
    after = run(a, new, c, y)
    d, path = aligned(before, after)
    monthly, dates = by_month(before, after)
    require(d["delta"] == monthly["delta"] == d["gross"] - d["costs"], "MATCHED_COSTS")
    impact = None
    fixed = None
    pretend = None
    unseen = None
    if is_pair:
        direct = [o for o in after.orders if o.signal.k == k]
        earned = sum(o.priced.net for o in direct)
        released = sum(o.priced.net for o in after.orders if o.signal.k != k) - sum(before.net)
        require(earned + released == d["delta"], "SUM")
        count = len(direct)
        pretend, unseen = shadow(t, a, k, c, y)
        impact = decompose(before, after, k, False)
    else:
        impact = decompose(before, after, k, True)
        earned = impact["amounts"].get("exit", 0)
        released = impact["indirect"]
        count = impact["counts"].get("exit", 0)
        if kind in ("failure", "pp_exit", "c05", "friday", "baseline", "add_friday"):
            fixed = timing(a[new, False], before, c, new)
            fixed["rebook"] = d["delta"] - fixed["total"]
    require(sum(r["delta"] for r in impact["changes"]) == d["delta"] == earned + released, "DECOMPOSITION")
    first = before.metric
    last = after.metric
    row = dict(
        rule=k,
        comparison=kind,
        before=old,
        after=new,
        restart=y,
        cost=c,
        prior_trades=len(before.orders),
        trades=len(after.orders),
        gross_change=d["gross"],
        cost_change=d["costs"],
        prior_net=sum(before.net),
        net=sum(after.net),
        delta=d["delta"],
        prior_dd=first["dd"],
        dd=last["dd"],
        delta_dd=last["dd"] - first["dd"],
        exit_or_new_net=earned,
        exit_or_new_count=count,
        rescheduled=released,
        same_entries=fixed["total"] if fixed else None,
        hold_changed=fixed["affected"] if fixed else None,
        queue=fixed["rebook"] if fixed else None,
        shadow_net=pretend["net"] if pretend else None,
        shadow_trades=pretend["trades"] if pretend else None,
        old_lost=impact["counts"].get("lost", 0),
        new_released=impact["counts"].get("released", 0),
        outside_best_year=d["after_year"],
        outside_three=d["ex3"],
        anchor_loss_months=monthly["losing_months"],
        improved_months=monthly["helped"],
        on_losses=monthly["on_losses"],
        worse_months=monthly["hurt"],
        safe=measured(after)["safe"],
    )
    details = dict(row=row, annual=d["annual"], months=dates, impacts=impact, constant=fixed, shadow=pretend)
    return details, path, unseen


def conditions(by, independent):
    ok = dict(standalone=independent, safe=True, direct=True, increment=True, calibrated=True, free=True)
    for year, group in by.items():
        for c, d in group.items():
            u = d["row"]
            ok["safe"] &= u["safe"]
            ok["direct"] &= u["exit_or_new_net"] > 0
            ok["increment"] &= u["delta"] > 0
            shadow = d["shadow"]
            ok["free"] &= shadow["safe"] and shadow["net"] > 0 and shadow["ex1"] > 0
            if int(year) in STARTS and c in BOTH:
                ok["calibrated"] &= robust(d["bounds"]) and robust(d["free_bounds"])
    return dict(checks=ok, passed=all(ok.values()))


def evaluate(check=False):
    summary = read(SUMMARY)
    keys = summary["selected"]
    t = build()
    a = schedule(t)
    pace = src.Pacer()
    details = {}
    rows, changes = [], []
    for y in PERIOD:
        contrasts = {}
        levels = {}
        for kind, k, left, right in comparisons():
            target = details.setdefault(kind, {}).setdefault(k, {})[str(y)] = {}
            for c in COSTS:
                d, net, untaken = compare(t, a, kind, k, left, right, c, y)
                target[c] = d
                rows.append(d["row"])
                for effect in d["impacts"]["changes"]:
                    changes.append(dict(rule=k, comparison=kind, restart=y, cost=c, **effect))
                if c in BOTH and y in STARTS:
                    contrasts[kind, k, c] = net
                    if kind == "pair":
                        levels[k, c] = untaken
            pace.pace()
        if contrasts:
            for (kind, k, c), bounds in sample(contrasts, DIFF, pace).items():
                details[kind][k][str(y)][c]["bounds"] = bounds
            for (k, c), bounds in sample(levels, NOMINAL, pace).items():
                details["pair"][k][str(y)][c]["free_bounds"] = bounds
        print("Contrasts", y, len(rows), len(changes), flush=True)
    outcomes = {k: conditions(data, k in summary["qualified"]) for k, data in details["pair"].items()}
    verified = [k for k in keys if k in outcomes and outcomes[k]["passed"]]
    result = dict(nominated=keys, assessments=outcomes, passed=verified, promotion_eligible=False)
    publish(OUT, details, check)
    publish(TABLE, content(rows), check)
    publish(TRACES, content(changes), check)
    publish(PLACEMENT, result, check)
    print("Nominated", keys, "joint", verified)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
