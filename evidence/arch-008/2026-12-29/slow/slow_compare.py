"""Separate the same-entry holding effect, subsequent seat changes and true incumbent displacement."""

from __future__ import annotations
from collections import defaultdict
from dataclasses import replace
import argparse
from slow_rules import HERE, ANCHOR, DAYS, BOTH, STARTS, FIRST, require, read, publish, src
from slow_book import TRIAL, BRIEF, FREE, OVERLAY, PRODUCT, LAG, ORIGINAL, build, schedule, view, run, operate, measured
from slow_eval import PERIOD, SUMMARY, NOMINAL, DIFF
from next_compare import decompose, robust
from protect_eval import aligned
from balance_eval import sample
from next_increment import aligned as by_month
from next_placement import obstruction, available, unchanged
from quality_book import settle
from protect_labels import content

OUT = HERE / "comparisons.json.gz"
TABLE = HERE / "comparisons.csv"
TRACES = HERE / "changes.csv"
PLACEMENT = HERE / "placement.json"
COSTS = (*BOTH, *LAG)


def comparisons(keys):
    for k in TRIAL:
        yield "horizon", k, BRIEF[k], k
        yield "spacing", k, FREE[k], k
        yield "pair", k, ANCHOR[PRODUCT[k]], OVERLAY[k]
    yield "copper", "audit-F", "C05", "audit-F"
    for k in keys:
        yield "portfolio", k, "original", k + "+original"


def timing(w, after, c, baseline):
    # Anchor the counterfactual to entries that were actually accepted by the longer policy.
    amounts = []
    for o in after.orders:
        lookup = replace(o.signal, k=baseline)
        path, cash = settle(w, lookup, c, 1)
        require(o.quantity == 1 and path.start == o.leg.start and path.end <= o.leg.end, "MATCHED_ENTRY")
        amounts.append((o.signal.i, path.end, o.leg.end, o.priced.net - cash.net))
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
    is_pool = kind == "portfolio"
    is_pair = kind == "pair"
    before = run(a, old, c, y)
    if is_pool:
        after = operate(view(t, [k], include=True), c, y, mode=ORIGINAL, check=c in BOTH)
    else:
        after = run(a, new, c, y)
    d, path = aligned(before, after)
    monthly, dates = by_month(before, after)
    require(d["delta"] == monthly["delta"] == d["gross"] - d["costs"], "MATCHED_COSTS")
    impact = None
    hog = None
    fixed = None
    pretend = None
    unseen = None
    if is_pool or is_pair:
        direct = [o for o in after.orders if o.signal.k == k]
        earned = sum(o.priced.net for o in direct)
        released = sum(o.priced.net for o in after.orders if o.signal.k != k) - sum(before.net)
        require(earned + released == d["delta"], "SUM")
        count = len(direct)
        if is_pool:
            hog = unchanged(before, after)
            impact = pool_changes(before, after, k)
        else:
            pretend, unseen = shadow(t, a, k, c, y)
            impact = decompose(before, after, k, False)
    else:
        impact = decompose(before, after, k, True)
        earned = impact["amounts"].get("exit", 0)
        released = impact["indirect"]
        count = impact["counts"].get("exit", 0)
        if kind == "horizon":
            fixed = timing(a[old, False], after, c, old)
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
        worse_months=monthly["hurt"],
        safe=measured(after)["safe"],
    )
    details = dict(row=row, annual=d["annual"], months=dates, impacts=impact, constant=fixed, hog=hog, shadow=pretend)
    return details, path, unseen


def pool_changes(before, after, k):
    # Portfolio positions can be resized or switched to other contracts, even on the same date.
    u = {o.signal.key: o for o in before.orders}
    v = {o.signal.key: o for o in after.orders}
    changes = []
    counts = defaultdict(int)
    for key in sorted(u.keys() | v.keys()):
        left, right = u.get(key), v.get(key)
        one = left.priced.net if left else 0
        two = right.priced.net if right else 0
        if left and right and one == two and left.quantity == right.quantity:
            continue
        s = (left or right).signal
        kind = "direct" if s.k == k else "lost" if right is None else "released" if left is None else "resize"
        counts[kind] += 1
        changes.append(
            dict(
                date=DAYS[s.i],
                contract=s.month,
                side=s.side,
                change=kind,
                before=one,
                after=two,
                delta=two - one,
                old_exit=left.leg.reason if left else None,
                new_exit=right.leg.reason if right else None,
            )
        )
    return dict(counts=dict(counts), changes=changes)


def conditions(by, pool, independent):
    ok = dict(standalone=independent, safe=True, direct=True, increment=True, calibrated=True)
    if pool:
        ok["hog"] = True
    else:
        ok["free"] = True
    for year, group in by.items():
        for c, d in group.items():
            u = d["row"]
            ok["safe"] &= u["safe"]
            ok["direct"] &= u["exit_or_new_net"] > 0
            ok["increment"] &= u["delta"] > 0
            corrected = int(year) in STARTS and c in BOTH
            if corrected:
                ok["calibrated"] &= robust(d["bounds"])
            if pool:
                ok["hog"] &= d["hog"]["identical"]
            else:
                shadow = d["shadow"]
                ok["free"] &= shadow["safe"] and shadow["net"] > 0 and shadow["ex1"] > 0
                if corrected:
                    ok["calibrated"] &= robust(d["free_bounds"])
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
        for kind, k, left, right in comparisons(keys):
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
    outcomes = {}
    for kind in ("pair", "portfolio"):
        outcomes[kind] = {
            k: conditions(data, kind == "portfolio", k in summary["qualified"])
            for k, data in details.get(kind, {}).items()
        }
    verified = [k for k in keys if all(outcomes[g][k]["passed"] for g in outcomes)]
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
