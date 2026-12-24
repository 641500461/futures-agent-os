"""Describe scoped opportunities, shared dates, concentration and the two actual legs."""

from __future__ import annotations

from collections import Counter
from statistics import median
from math import ceil

from spread_source import DAYS, TIERS, START, PRODUCTS, budget, require
from spread_signals import KEYS, PEERS, RULE
from spread_account import WALK, identity

FAMILIES = RULE["families"]


def reference(scores):
    def priority(name):
        row = scores[name]
        a = row["metrics"]["base"]
        s = row["metrics"]["stress"]
        clean = all(not m[k] for m in (a, s) for k in ("breach", "margin_call", "incomplete", "over_cap"))
        group = 0 if a["trades"] >= 30 and clean else 1 if a["trades"] >= 30 else 2 if a["trades"] else 3
        return group, -min(a["ex3"], s["ex3"]), row["tier"], row["key"]

    names = [name for name in scores if name != WALK]
    eligible = [name for name in names if scores[name]["metrics"]["base"]["trades"]]
    highest = min(eligible, key=lambda k: (-scores[k]["metrics"]["base"]["net"], priority(k))) if eligible else None
    ref = min(names, key=priority)
    return dict(ref=ref, net=highest, group=priority(ref)[0])


def quantile(values, rank):
    return values[ceil(rank * len(values)) - 1] if values else None


def signals(archive, p, group):
    return [
        (r["day"], k, offer)
        for r in archive
        for k, offer in r["markets"].get(p, {}).get("signals", {}).items()
        if group == "all" or k.startswith(group)
    ]


def capacity(cells, entries, tier):
    metrics = [v["metrics"] for v in cells]
    bases = [v["base"] for v in metrics]
    known = sorted(e["risk"] for d, k, e in entries)
    fits = sum(x <= budget(tier, START) for x in known)
    totals = Counter()
    for m in bases:
        totals.update(m["stages"])
    blocked = totals["budget"]
    signals = sum(m["signals"] for m in bases)
    held = sum(m["held"] for m in bases)
    granted = totals["band"] + totals["empty"] + totals["trades"] + totals["unresolved"]
    require(signals == held + blocked + totals["capital"] + granted and signals <= len(known), "BUDGET_FLOW")
    require(signals == len(known) or any(m["incomplete"] for m in bases), "LOST_SIGNAL")
    sample = [m for m in metrics if m["base"]["trades"]]
    positive = [m for m in metrics if m["base"]["net"] > 0]
    both = [m for m in positive if m["stress"]["net"] > 0]
    return dict(
        tier=tier,
        rules=len(bases),
        signals=len(known),
        fit=fits,
        stopped=len(known) - signals,
        distinct_dates=len({d for d, k, e in entries}),
        q25=quantile(known, 0.25),
        q50=quantile(known, 0.50),
        q75=quantile(known, 0.75),
        q90=quantile(known, 0.90),
        held=held,
        blocked=blocked,
        capital=totals["capital"],
        granted=granted,
        empty=totals["empty"],
        band=totals["band"],
        unresolved=totals["unresolved"],
        fills=totals["trades"],
        breach=sum(m["breach"] for m in bases),
        excess=sum(m["excess"] for m in bases),
        stressed_breach=sum(m["stress"]["breach"] for m in metrics),
        filled=len(sample),
        sample=sum(m["trades"] >= 30 for m in bases),
        gross=sum(m["gross"] > 0 for m in bases),
        positive=len(positive),
        both=len(both),
        ex3=sum(min(m["base"]["ex3"], m["stress"]["ex3"]) > 0 for m in both),
        median_net=round(median(m["base"]["net"] for m in sample)) if sample else None,
        median_stress=round(median(m["stress"]["net"] for m in sample)) if sample else None,
        economic=sum(row["gate"]["economic"] for row in cells),
        executable=sum(row["gate"]["executable"] for row in cells),
        strong=sum(row["gate"]["strong"] for row in cells),
    )


def breakdown(archive, p, scores):
    result = {}
    for tag in ("all", *FAMILIES):
        entries = signals(archive, p, tag)
        table = []
        for tier in TIERS:
            records = [scores[identity(key, tier)] for key in KEYS if tag == "all" or key.startswith(tag)]
            table.append(capacity(records, entries, tier))
        result[tag] = table
    return result


def locate(archive, p, row, order):
    key, begin, end, before, cap, net, fee, slip = order
    i = begin + row["offset"]
    j = end + row["offset"]
    entry = archive[i]["markets"][p]
    event = entry["signals"][key]
    path = event["paths"]["base"]
    require(path["through"] == DAYS[j] and event["risk"] <= cap and event["reserve"] <= before, "TRADE_POINTER")
    gross = list(map(sum, zip(*path["marks"], strict=True)))
    charges = [a + b for a, b, *_ in path["costs"]]
    friction = [c[4] + c[5] for c in path["costs"]]
    leg_net = [g - f - s for g, f, s in zip(gross, charges, friction, strict=True)]
    require((sum(leg_net), sum(charges), sum(friction)) == (net, fee, slip), "TRADE_ATTRIBUTION")
    return i, j, event, path, leg_net


def legs(archive, p, row, products):
    """Reversing the reference product may reproduce a trade economically. Count by date and actual directions."""
    key = row["key"]
    mirror = key.startswith("P") and PEERS[PEERS[p][0]][0] == p
    peer = PEERS[p][0] if mirror else None
    match = {}
    if peer:
        other = products[peer]["scores"][identity(key, row["tier"])]
        for trade in other["ledger"]:
            i, j, e, path, nets = locate(archive, peer, other, trade)
            match[i] = (j, e["side"], e["months"], path["start"], path["end"], trade[5])
    counts = Counter()
    for order in row["ledger"]:
        i, j, event, path, nets = locate(archive, p, row, order)
        if len(nets) != 2:
            continue
        counts["dual"] += 1
        counts["first"] += nets[0]
        counts["second"] += nets[1]
        counts["positive"] += int(sum(nets) > 0)
        counts["offset"] += int(sum(nets) > 0 and min(nets) < 0)
        counts["impact"] += sum(path["impact"][:2])
        if i in match:
            finish, direction, contract, entry, exit_time, pnl = match[i]
            require(contract == event["months"][::-1], "REVERSED_DELIVERY")
            counts["same_day"] += 1
            if direction == -event["side"]:
                counts["same_position"] += 1
                if (finish, entry, exit_time) == (j, path["start"], path["end"]):
                    require(order[5] == pnl, "MIRROR_CASH")
                    counts["mirror"] += 1
    if counts["dual"]:
        require(counts["first"] + counts["second"] == row["metrics"]["base"]["net"], "JOINT_PNL")
    return dict(
        peer=peer,
        **{k: counts[k] for k in "dual first second positive offset impact same_day same_position mirror".split()},
    )


def analyze(archive, products):
    overview = {}
    for p in PRODUCTS:
        scores = products[p]["scores"]
        contributions = {
            tag: legs(archive, p, row, products)
            for tag, row in scores.items()
            if tag != WALK and row["key"][:1] in ("P", "T") and row["key"] != "T4"
        }
        # Exact path identities count for explanation only; the precommitted correction is never reduced.
        curves = {
            tuple(map(tuple, row["daily"]))
            for tag, row in scores.items()
            if tag != WALK and row["metrics"]["base"]["trades"]
        }
        overview[p] = dict(
            selection=reference(scores),
            capacity=breakdown(archive, p, scores),
            legs=contributions,
            different_curves=len(curves),
        )
    return overview
