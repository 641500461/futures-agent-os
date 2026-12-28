"""Separate signal selection, gap damage and attributable cash without changing the fixed ranking tests."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from types import SimpleNamespace

from protect_rules import HERE, PRODUCTS, PP, CU, HOG, TIERS, IDEAS, read, publish, require, src
from protect_book import SPECS, POOLS, FIVE, CHALLENGES, Panel, identity, panel, operate, summary
from protect_eval import LEDGER, BOTH, STARTS
from focus_sensitivity import adjusted
from cashbook import price

OUTPUT = HERE / "diagnostic-results.json.gz"


def gap_parts(t):
    """First prints on the held month. A favorable gap above a limit cannot be booked above the target."""
    leg = t.leg
    require(len(leg.carry) == t.end - t.begin, "CARRY_COUNT")
    out = []
    for j, (stamp, change, room) in enumerate(leg.carry, 1):
        at_exit = stamp == leg.end
        booked = min(change, sum(leg.marks[-1])) if at_exit and leg.reason == "target" else change
        if change <= -room:
            require(
                at_exit and leg.reason == "stop" and leg.gap == int(change < -room) and sum(leg.marks[-1]) == change,
                "GAP_STOP",
            )
        out.append(dict(day=j, time=stamp, opening=change, booked=booked, room=room, over=max(0, -room - change)))
    return out


def match(t):
    return (t.products[0], t.months[0], t.leg.start, t.side)


def fill_change(a, b):
    left = {match(t): t for t in a.orders}
    right = {match(t): t for t in b.orders}
    require(len(left) == len(a.orders) and len(right) == len(b.orders), "UNIQUE_ENTRIES")
    common = left.keys() & right.keys()
    same = sum(left[k].leg.end == right[k].leg.end and left[k].priced == right[k].priced for k in common)
    changed = sum(right[k].priced.net - left[k].priced.net for k in common)
    extra = sum(right[k].priced.net for k in right.keys() - common)
    lost = sum(left[k].priced.net for k in left.keys() - common)
    require(changed + extra - lost == b.cash - a.cash, "FILL_CHANGE")
    return dict(
        shared=len(common),
        identical=same,
        repriced=changed,
        added=len(right) - len(common),
        extra=extra,
        dropped=len(left) - len(common),
        lost=lost,
        delta=b.cash - a.cash,
    )


def leg_totals(orders):
    rows = list(orders)
    parts = [v for t in rows for v in gap_parts(t)]
    clipped = sum(v["booked"] for v in parts)
    net = sum(t.priced.net for t in rows)
    fees = sum(t.priced.fee_in + t.priced.fee_out for t in rows)
    slip = sum(t.priced.slip_in + t.priced.slip_out for t in rows)
    gross = sum(sum(sum(mark) for mark in t.leg.marks) for t in rows)
    require(net == gross - fees - slip, "GROSS_NET")
    ticks = sum(t.leg.costs[0][4] + t.leg.costs[0][5] for t in rows)
    jumped = sum(j["over"] > 0 for j in parts)
    beyond = sum(t.leg.gap for t in rows)
    require(beyond >= jumped, "GAP_DECOMPOSITION")
    return dict(
        trades=len(rows),
        overnights=len(parts),
        carried=sum(t.begin < t.end for t in rows),
        raw=sum(v["opening"] for v in parts),
        jump=clipped,
        other=gross - clipped,
        fees=fees,
        slip=slip,
        net=net,
        adverse=sum(min(0, v["booked"]) for v in parts),
        worst=min((v["booked"] for v in parts), default=0),
        gap_stops=jumped,
        intraday_stops=beyond - jumped,
        over=sum(v["over"] for v in parts),
        breach=sum(-t.priced.net > t.cap for t in rows),
        loss_over_plan=sum(-t.priced.net > t.risk for t in rows),
        ticks=ticks,
        extra_tick_net=net - ticks,
        target=sum(t.leg.reason == "target" for t in rows),
        short=sum(t.side == -1 for t in rows),
        stopped=sum(t.leg.reason == "stop" for t in rows),
        wins=sum(t.priced.net > 0 for t in rows),
        short_net=sum(t.priced.net for t in rows if t.side == -1),
    )


def group_by(b, form):
    seq = defaultdict(list)
    for t in b.orders:
        seq[form(t)].append(t)
    groups = {k: leg_totals(v) for k, v in sorted(seq.items())}
    require(sum(v["net"] for v in groups.values()) == b.metric["net"], "CONTRIBUTION")
    return groups


def revised_panel(x):
    """Prior dated tariff assumptions on identical signals, costs rebooked each side."""
    return Panel(
        x.days,
        {
            p: tuple(
                {k: adjusted(p, d, e) for k, e in a.items()} if a else a
                for d, a in zip(x.days, x.signals[p], strict=True)
            )
            if p in (PP, CU, HOG)
            else x.signals[p]
            for p in PRODUCTS
        },
    )


def audit_fills(x, spec, b, case):
    """Hold these entries fixed solely to isolate the exit mechanics. Never treat this as a funded strategy."""
    if spec.group not in (PP, CU):
        return {}
    p = spec.group
    parent = spec.rules[0][1]
    if not ((p == CU and parent in ("B0", "CN", "CFX")) or (p == PP and parent in ("B2", "S0"))):
        return {}
    alt = {}
    start = len(x.days) - len(b.days)
    for key, r in IDEAS[p].items():
        if key == parent or len(r) != 3 or r[1] != ("B2" if p == PP else "B0"):
            continue
        if parent == "S0" and key == "B2":
            continue
        tally = Counter()
        for t in b.orders:
            event = x.signals[p][start + t.begin][key]
            leg = event["paths"]["base"]
            require(not isinstance(leg, str) and t.leg.start == leg["start"] and t.side == event["side"], "FIXED_FILLS")
            cash = price(SimpleNamespace(**leg), case).net
            tally["trades"] += 1
            tally["anchor"] += t.priced.net
            tally["alternate"] += cash
            tally["reduced"] += int(leg["end"] < t.leg.end)
            tally["longer"] += int(leg["end"] > t.leg.end)
            tally["target"] += int(leg["reason"] == "target")
            tally["change"] += cash - t.priced.net
            tally["improved"] += int(cash > t.priced.net)
            tally["worse"] += int(cash < t.priced.net)
            tally["denied"] += int(event["risk"] > t.cap)
            tally["denied_net"] += cash if event["risk"] > t.cap else 0
        require(
            tally["anchor"] == b.metric["net"] and tally["alternate"] - tally["anchor"] == tally["change"],
            "ENTRY_COHORT",
        )
        label = {"PT": "S2", "P15": "S15", "P25": "S25"}[key] if parent == "S0" else key
        alt[label] = dict(tally)
    return alt


def dependency(x, spec, b, c, first):
    if spec.group != FIVE or spec.name.split("-")[0] not in ("anchor", "focus"):
        return {}
    out = {}
    for p in PRODUCTS:
        other = operate(x, spec.without(p), c, first=first)
        m = summary(other, True)
        contribution = sum(t.priced.net for t in b.orders if t.products == (p,))
        effect = fill_change(b, other)
        replacement = other.cash - b.cash + contribution
        out[p] = dict(
            contribution=contribution,
            substitution=replacement,
            net=m["net"],
            trades=m["trades"],
            dd=m["dd"],
            excess=m["breach"],
            cohort=m["cohort_over"],
            tail=m["after_both"],
            matches=effect,
        )
    require(sum(v["contribution"] for v in out.values()) == b.metric["net"], "POOL_COMPONENTS")
    return out


def detail(x, tariffs, spec, year, c, scores):
    b = operate(x, spec, c, first=year)
    require(summary(b, True) == scores[c], "ACCOUNT_REPLAY")
    result = leg_totals(b.orders)
    require(result["net"] == scores[c]["net"] and result["overnights"] == scores[c]["overnights"], "CARRY_REPLAY")
    annual = group_by(b, lambda t: b.days[t.begin][:4])
    require(all(annual.get(y, {}).get("net", 0) == v for y, v in scores[c]["annual"].items()), "ANNUAL_NET")
    challenge = {}
    for variant, (_, mode) in CHALLENGES.items():
        if mode != c:
            continue
        other = operate(x, spec, variant, first=year)
        require(other.metric["net"] == scores[variant]["net"], "CHALLENGE")
        challenge[variant] = fill_change(b, other)
    dated = operate(tariffs, spec, c, first=year)
    tariff = fill_change(b, dated)
    tariff.update(net=dated.metric["net"], breach=dated.metric["breach"], dd=dated.metric["dd"])
    if spec.group == PP:
        require(tariff["identical"] == len(b.orders) == len(dated.orders), "PP_TARIFF")
    out = dict(
        overall=result,
        annual=annual,
        challenge=challenge,
        tariff=tariff,
        same_entries=audit_fills(x, spec, b, c),
        without=dependency(x, spec, b, c, year),
    )
    if spec.group in POOLS:
        out["components"] = group_by(b, lambda t: t.products[0])
    if spec.group == PP and spec.tier == TIERS[PP]:
        out["higher_limit"] = fill_change(b, operate(x, SPECS[PP, identity(spec.rules[0][1], 5000)], c, first=year))
    return out


def diagnose(check=False):
    x = panel()
    tariffs = revised_panel(x)
    cash = read(LEDGER)
    pace = src.Pacer()
    out = {}
    for first in STARTS:
        target = out[str(first)] = {}
        for (p, name), spec in SPECS.items():
            values = cash[str(first)]["accounts"][p][name]
            target.setdefault(p, {})[name] = {c: detail(x, tariffs, spec, first, c, values) for c in BOTH}
            pace.pace()
        print("Attribution", first, len(SPECS) * 2, flush=True)
    publish(OUTPUT, out, check)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    diagnose(a.parse_args().check)
