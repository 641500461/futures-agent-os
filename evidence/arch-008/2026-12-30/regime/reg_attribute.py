"""Explain existing fills by trading-session boundary, delivery month and calendar P&L. No order decisions."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date
from itertools import product

from reg_rules import HERE, BOTH, DAYS, read, publish, require
from reg_book import STATES, build
from reg_compare import OUT as COMPARISONS
from reg_eval import PERIOD, SUMMARY
from next_overlap import stamp
from slow_output import read_rows
from protect_labels import content

PLAN = HERE / "attribution-plan.json"
MONEY = ("friday_tail", "next_open", "later_move", "friction", "extra_net", "removed_net")
INDEX = {d: i for i, d in enumerate(DAYS)}


def gross(u):
    return sum(map(sum, u["marks"]))


def split_hold(old, friday):
    """Signed contribution of *avoiding* each remaining portion of the original holding period."""
    n = len(friday["marks"])
    require(
        old["start"] == friday["start"]
        and old["end"] > friday["end"]
        and n <= len(old["marks"])
        and old["marks"][: n - 1] == friday["marks"][:-1],
        "ORDERED",
    )
    cutoff = friday["through"]
    require(
        date.fromisoformat(cutoff).weekday() == 4
        and stamp(friday["end"]) == cutoff + "T14:45"
        and friday["reason"] == "calendar",
        "FRIDAY_CUTOFF",
    )
    marked = sum(map(sum, old["marks"][:n]))
    jump = 0
    opened = ""
    if len(old["marks"]) > n:
        when, jump, _ = old["carry"][n - 1]
        opened = stamp(when)
        require(friday["end"] < when <= old["end"] and len(old["carry"]) == len(old["marks"]) - 1, "NEXT_SESSION")
    return dict(
        cutoff=cutoff,
        opened=opened,
        same_evening=int(bool(opened) and opened[:10] == cutoff),
        friday_tail=gross(friday) - marked,
        next_open=-jump,
        later_move=marked + jump - gross(old),
    )


def attribute(t, v):
    i = INDEX[v["day"]]
    before, after = (v[k + "_status"] == "trades" for k in ("c05", "friday"))
    old_net, new_net = v["c05_net"], v["friday_net"]
    match = dict(kind="blocked", cutoff="", opened="", same_evening=0, **dict.fromkeys(MONEY, 0))
    if before and after:
        paths = [t.paths[i, "SHFE.cu", k]["base"] for k in ("C05", "audit-F")]
        for u, key in zip(paths, ("c05", "friday"), strict=True):
            require(stamp(u["start"]) == v[key + "_open"] and stamp(u["end"]) == v[key + "_exit"], "SAME_TIMES")
        a, b = paths
        if a["end"] == b["end"]:
            require(gross(a) == gross(b) and old_net == new_net, "UNCHANGED")
            match.update(kind="unchanged")
        else:
            pieces = split_hold(a, b)
            friction = (gross(a) - old_net) - (gross(b) - new_net)
            match.update(**pieces, kind="earlier", friction=friction)
    elif after:
        match.update(kind="extra", extra_net=new_net)
    elif before:
        match.update(kind="removed", removed_net=-old_net)
    require(sum(match[f] for f in MONEY) == v["change"] == new_net - old_net, "COMPLETENESS")
    keys = (
        "restart",
        "cost",
        "day",
        "contract",
        "side",
        "level",
        "expansion",
        "c05_exit",
        "friday_exit",
        "c05_net",
        "friday_net",
    )
    return {**{k: v[k] for k in keys}, **match, "delta": v["change"]}


def joint(rows, y, c, ref):
    results = []
    subset = [v for v in rows if (v["restart"], v["cost"]) == (y, c)]
    for level, expansion in product(("all", *STATES["level"]), ("all", *STATES["expansion"])):
        cell = [u for u in subset if level in ("all", u["level"]) and expansion in ("all", u["expansion"])]
        terms = {f: sum(u[f] for u in cell) for f in (*MONEY, "c05_net", "friday_net", "delta")}
        counts = Counter(u["kind"] for u in cell)
        require(sum(terms[f] for f in MONEY) == terms["delta"] == terms["friday_net"] - terms["c05_net"], "CROSS_SUM")
        if "all" in (level, expansion):
            previous = ref[str(y)][c][level if expansion == "all" else expansion]
            require(
                terms["delta"] == previous["delta"]
                and len(cell) == previous["proposals"]
                and counts["earlier"] == previous["changed"]
                and counts["extra"] == previous["released"]
                and counts["removed"] == previous["lost"],
                "MARGINAL",
            )
        results.append(
            dict(
                restart=y,
                cost=c,
                level=level,
                expansion=expansion,
                signals=len(cell),
                earlier=counts["earlier"],
                extra=counts["extra"],
                removed=counts["removed"],
                unchanged=counts["unchanged"],
                blocked=counts["blocked"],
                next_session=sum(bool(u["opened"]) for u in cell),
                same_evening=sum(u["same_evening"] for u in cell),
                positive=sum(u["delta"] > 0 for u in cell),
                negative=sum(u["delta"] < 0 for u in cell),
                without_2025=sum(u["delta"] for u in cell if not u["day"].startswith("2025")),
                **terms,
            )
        )
    return results


def amounts(rows):
    total = Counter()
    for v in rows:
        total[v["month"]] += v["net"]
    return total


def by_contract(ledger, y, c, kind, k, left, right, expected):
    old = amounts(ledger[left, y, c]) if left else {}
    new = amounts(ledger[right, y, c])
    months = sorted(old.keys() | new.keys())
    values = [new.get(h, 0) - old.get(h, 0) for h in months]
    require(sum(values) == expected, "ATTRIBUTION_NET")
    info = dict(restart=y, cost=c, kind=kind, rule=k, before=left, after=right)
    detail = [
        dict(**info, contract=h, old_net=old.get(h, 0), new_net=new.get(h, 0), delta=v, without=expected - v)
        for h, v in zip(months, values, strict=True)
    ]
    best, worst = max([0, *values]), min([0, *values])
    report = dict(
        **info,
        contracts=len(values),
        positive=sum(x > 0 for x in values),
        negative=sum(x < 0 for x in values),
        unchanged=values.count(0),
        net=expected,
        best=months[values.index(best)] if best else "",
        largest_gain=best,
        less_best=expected - best,
        worst=months[values.index(worst)] if worst else "",
        largest_loss=worst,
        less_worst=expected - worst,
    )
    return report, detail


def months(k, y, c, pair):
    """Use marks with both legs of costs, including months when no trade closes."""
    source = pair["row"]
    data = pair["months"]
    require(len(data) == (2027 - y) * 12 and len({d for d, *_ in data}) == len(data), "MONTHS")
    for year, delta in pair["annual"].items():
        require(sum(n for d, _, n in data if d[:4] == str(year)) == delta, "MARKED_YEAR")
    require(
        sum(n for _, _, n in data) == source["delta"] and sum(b for _, b, _ in data) == source["prior_net"],
        "MARKED_NET",
    )
    result = []
    for label, side in (("negative", -1), ("zero", 0), ("positive", 1)):
        block = [(b, n) for _, b, n in data if (b > 0) - (b < 0) == side]
        v = dict(
            restart=y,
            cost=c,
            rule=k,
            before=source["before"],
            after=source["after"],
            initial=label,
            months=len(block),
            improved=sum(n > 0 for _, n in block),
            same=sum(n == 0 for _, n in block),
            worse=sum(n < 0 for _, n in block),
            losses_after=sum(b + n < 0 for b, n in block),
            prior_net=sum(b for b, _ in block),
            net=sum(b + n for b, n in block),
            change=sum(n for _, n in block),
        )
        if label == "negative":
            require(
                v["change"] == source["on_losses"]
                and v["improved"] == source["improved_months"]
                and v["worse"] == source["worse_months"]
                and v["months"] == source["anchor_loss_months"],
                "WEAK_MONTHS",
            )
        result.append(v)
    return result


def calculate():
    plan = read(PLAN)
    require(plan["promotion_eligible"] is False and plan["after"] == "bfd590e", "BOUNDARY")
    t = build()
    vol = read(HERE / "volatility.json")
    rows = [attribute(t, v) for v in read_rows(HERE / "copper-signals.csv") if v["cost"] in BOTH]
    ledger = defaultdict(list)
    for v in read_rows(HERE / "orders.csv"):
        ledger[v["account"], v["restart"], v["cost"]].append(v)
    accounts = read(SUMMARY)["accounts"]
    paired = read(COMPARISONS)
    cross, concentration, detail, impact = [], [], [], []
    for y, c in product(PERIOD, BOTH):
        cross.extend(joint(rows, y, c, vol))
        for k, account in accounts.items():
            v = account["baseline"][str(y)][c]
            report, dates = by_contract(ledger, y, c, "account", k, "", k, v["net"])
            concentration.append(report)
            detail.extend(dates)
        for group, k in [("copper", "all"), *(("pair", k) for k in paired["pair"])]:
            pair = paired[group][k][str(y)][c]
            v = pair["row"]
            report, dates = by_contract(ledger, y, c, "difference", k, v["before"], v["after"], v["delta"])
            concentration.append(report)
            detail.extend(dates)
            impact.extend(months(k, y, c, pair))
    require((len(cross), len(concentration), len(impact)) == (96, 828, 738), "COVERAGE")
    return {
        "friday-dates": rows,
        "friday-groups": cross,
        "delivery-summary": concentration,
        "deliveries": detail,
        "paired-months": impact,
    }


def evaluate(check):
    data = calculate()
    for name, rows in data.items():
        publish(HERE / (name + ".csv"), content(rows), check)
    print("Fixed-fill attribution", {name: len(rows) for name, rows in data.items()})


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
