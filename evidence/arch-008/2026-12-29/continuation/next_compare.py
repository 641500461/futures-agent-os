"""Per-product paired tests. A change in incumbent trades is not a return earned by a new rule."""

from __future__ import annotations
import argparse
from collections import Counter
from next_rules import PLAN, STARTS, HERE, BOTH, SPECS, CU, DAYS, require, read, publish, src
from next_book import LAG, build, view, operate, measured
from next_eval import YEARS, SUMMARY, DIFF, NOMINAL, schedule, run
from next_placement import isolate
from protect_eval import aligned
from balance_eval import sample
from quality_contrast import robust
from comp_contribution import identity
from protect_labels import content

OUT = HERE / "product-comparison.json.gz"
TABLE = HERE / "product-comparison.csv"
TRACES = HERE / "product-effects.csv"


def account(b):
    m = measured(b)
    return {
        k: m[k]
        for k in (
            "trades",
            "net",
            "gross",
            "fee",
            "slip",
            "annual",
            "ex1",
            "ex3",
            "dd",
            "positive_years",
            "safe",
            "breach",
            "flow",
            "peak_margin",
            "peak_risk",
            "worst",
        )
    }


def decompose(original, changed, k, copper):
    """Match copper fills by entry date. For overlays match only the old rule, even on a replacement day."""
    old = {o.signal.i: o for o in original.orders}
    observed = {o.signal.i: o for o in changed.orders if copper or o.signal.k != k}
    direct = [] if copper else [o for o in changed.orders if o.signal.k == k]
    effects = []

    def change(one, two, what):
        sig = (one or two).signal
        before = one.priced.net if one else 0
        after = two.priced.net if two else 0
        return dict(
            date=DAYS[sig.i],
            contract=sig.month,
            side=sig.side,
            change=what,
            before=before,
            after=after,
            delta=after - before,
            old_exit=one.leg.reason if one else None,
            new_exit=two.leg.reason if two else None,
        )

    unchanged = 0
    for i in sorted(old.keys() | observed.keys()):
        one, two = old.get(i), observed.get(i)
        if one and two:
            if copper:
                require(
                    one.leg.start == two.leg.start
                    and one.signal.month == two.signal.month
                    and one.signal.side == two.signal.side
                    and one.risk == two.risk,
                    "CU_MATCH",
                )
            else:
                require(identity(one) == identity(two), "SAME_LOT")
            if one.leg.end == two.leg.end and one.priced.net == two.priced.net:
                unchanged += 1
            else:
                effects.append(change(one, two, "exit"))
        else:
            effects.append(change(one, two, "lost" if one else "released"))
    effects.extend(change(None, t, "direct") for t in direct)
    amounts = Counter()
    count = Counter()
    for effect in effects:
        amounts[effect["change"]] += effect["delta"]
        count[effect["change"]] += 1
    require(sum(amounts.values()) == sum(changed.net) - sum(original.net), "PAIR")
    require(
        len(old) == count["exit"] + count["lost"] + unchanged
        and len(changed.orders) == count["exit"] + count["released"] + unchanged + count["direct"],
        "TRADE_ACCOUNTING",
    )
    return dict(
        same=unchanged,
        counts=dict(count),
        amounts=dict(amounts),
        indirect=amounts["lost"] + amounts["released"],
        changes=effects,
    )


def compare(t, a, k, y, c):
    p = SPECS[k]["p"]
    code = PLAN["anchors"][p]
    copper = p == CU
    original = run(a, code, c, y)
    new = run(a, k, c, y)
    if copper:
        changed = new
        shadow = None
        room = {}
    else:
        shadow, room = isolate(t, a, k, y, c)
        changed = operate(view(t, [code, k]), c, y, check=c in BOTH)
        require(sum(room.values()) == new.signals, "ROOM")
    delta, cash = aligned(original, changed)
    require(delta["delta"] == delta["gross"] - delta["costs"], "PAIR_COST")
    effect = decompose(original, changed, k, copper)
    require(
        effect["amounts"].get("exit", 0) + effect["indirect"] + effect["amounts"].get("direct", 0) == delta["delta"],
        "PAIR_LEDGER",
    )
    row = dict(
        ref=code,
        replacement=copper,
        before=account(original),
        standalone=account(new),
        after=account(changed),
        available=room,
        shadow=account(shadow) if shadow else None,
        diff=delta,
        effect=effect,
    )
    return row, cash, shadow.net if shadow else None, changed.net


def summary(k, y, c, v):
    a, b, d, e = v["before"], v["after"], v["diff"], v["effect"]
    m = v["shadow"] or {}
    return dict(
        rule=k,
        reference=v["ref"],
        restart=y,
        cost=c,
        standalone=v["standalone"]["net"],
        baseline=a["net"],
        after=b["net"],
        increment=d["delta"],
        baseline_dd=a["dd"],
        after_dd=b["dd"],
        shadow=m.get("net"),
        shadow_trades=m.get("trades"),
        shadow_ex1=m.get("ex1"),
        free=v["available"].get("free"),
        held=v["available"].get("held"),
        prior=v["available"].get("earlier_or_equal"),
        direct=e["amounts"].get("direct", 0),
        new_fills=e["counts"].get("direct", 0),
        same=e["same"],
        exit_effect=e["amounts"].get("exit", 0),
        missed=e["counts"].get("lost", 0),
        released=e["counts"].get("released", 0),
        displacement=e["indirect"],
        safe=b["safe"],
        ex3=d["ex3"],
    )


def conclusions(k, series, qualified):
    flags = dict(
        qualified=k in qualified,
        positive=True,
        safe=True,
        shadow=True,
        added=True,
        paired_bounds=True,
        absolute_bounds=True,
    )
    copper = SPECS[k]["p"] == CU
    for year, tests in series.items():
        for c, v in tests.items():
            flags["positive"] &= v["after"]["net"] > 0 and v["standalone"]["net"] > 0
            flags["safe"] &= v["after"]["safe"] and v["standalone"]["safe"]
            flags["added"] &= v["diff"]["delta"] > 0
            if not copper:
                flags["shadow"] &= (
                    v["shadow"]["net"] > 0 and v["shadow"]["ex1"] > 0 and v["effect"]["amounts"].get("direct", 0) > 0
                )
                flags["safe"] &= v["shadow"]["safe"]
            if int(year) in STARTS and c in BOTH:
                flags["paired_bounds"] &= robust(v["paired"])
                flags["absolute_bounds"] &= robust(v["absolute"]) and (copper or robust(v["residual"]))
    return dict(checks=flags, passed=all(flags.values()))


def evaluate(check=False):
    t = build()
    a = schedule(t)
    s = read(SUMMARY)
    pace = src.Pacer()
    result = {k: {} for k in SPECS}
    table = []
    changes = []
    for y in YEARS:
        diffs = {}
        levels = {}
        for k in SPECS:
            rows = result[k][str(y)] = {}
            for c in (*BOTH, *LAG):
                v, cash, shadow, after = compare(t, a, k, y, c)
                require(
                    v["standalone"]["net"] == s["accounts"][k]["baseline"][str(y)][c]["net"] if c in BOTH else True,
                    "CONSISTENCY",
                )
                table.append(summary(k, y, c, v))
                if c in BOTH:
                    changes.extend(dict(code=k, restart=y, case=c, **row) for row in v["effect"]["changes"])
                    if y in STARTS:
                        diffs[k, c] = cash
                        levels[k, c, "absolute"] = after
                        if shadow is not None:
                            levels[k, c, "residual"] = shadow
                rows[c] = v
            pace.pace()
        if y in STARTS:
            for (k, c), rows in sample(diffs, DIFF, pace).items():
                result[k][str(y)][c]["paired"] = rows
            for (k, c, z), rows in sample(levels, NOMINAL, pace).items():
                result[k][str(y)][c][z] = rows
        print("Aligned", y, len(diffs), len(levels), flush=True)
    gate = {k: conclusions(k, v, s["qualified"]) for k, v in result.items()}
    publish(OUT, dict(details=result, gate=gate, passed=[k for k, v in gate.items() if v["passed"]]), check)
    publish(TABLE, content(table), check)
    publish(TRACES, content(changes), check)
    print("Product pairs", len(table), "changes", len(changes), "passed", [k for k, v in gate.items() if v["passed"]])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
