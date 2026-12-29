"""Explain each change to a legacy fill without using missed profits to reprioritize entries."""

from __future__ import annotations
from datetime import datetime, timedelta
import argparse
from next_rules import HERE, BOTH, DAYS, HOG, read, publish, require
from next_book import ORIGINAL, build, view, operate
from next_eval import YEARS
from next_placement import OUT
from protect_labels import content
from comp_contribution import identity

LEDGER = HERE / "displacement.json"
TABLE = HERE / "displacement.csv"


def stamp(t):
    return (datetime(1970, 1, 1) + timedelta(minutes=t)).isoformat(timespec="minutes")


def trace(t, keys, year, c):
    journal = []
    b = operate(view(t, keys, include=True), c, year, mode=ORIGINAL, journal=journal, check=True)
    return b, {o.signal.key: o for o in b.orders}, {s.key: code for s, *_, code in journal}


def changes(t, k, year, c, m):
    base, before, states = trace(t, (), year, c)
    test, after, changed = trace(t, (k,), year, c)
    updates = []
    diff = {}
    for key in sorted(before.keys() | after.keys()):
        i, p, rule = key
        if rule == k:
            continue
        a, b = before.get(key), after.get(key)
        if a and b and identity(a) == identity(b):
            continue
        why = changed[key] if a else states[key]
        other = test if a else base
        occupying = [o for o in other.orders if o.signal.i <= i <= o.signal.i + o.end - o.begin]
        require(len(occupying) <= 1, "ONE_SEAT")
        blocker = occupying[0] if occupying and why in ("competing", "held") else None
        start = a or b
        original = a.priced.net if a else 0
        current = b.priced.net if b else 0
        delta = current - original
        diff[p] = diff.get(p, 0) + delta
        updates.append(
            dict(
                day=DAYS[i],
                product=p,
                rule=rule,
                change="resized" if a and b else "missed" if a else "released",
                reason=why,
                decision=start.signal.cut,
                entry=stamp(start.leg.start),
                exit=stamp(start.leg.end),
                original=original,
                current=current,
                delta=delta,
                seat=blocker.signal.k if blocker else None,
                seat_day=DAYS[blocker.signal.i] if blocker else None,
                seat_exit=stamp(blocker.leg.end) if blocker else None,
                seat_net=blocker.priced.net if blocker else None,
            )
        )
    extra = sum(o.priced.net for o in test.orders if o.signal.k == k)
    total = extra + sum(diff.values())
    require(
        total == sum(test.net) - sum(base.net) == m["delta"]["delta"]
        and extra == m["direct"]["net"]
        and sum(diff.values()) == m["rescheduled"],
        "DIFFERENCE",
    )
    require((not any(u["product"] == HOG for u in updates)) == m["hog"]["identical"], "HOG_ATTRIBUTION")
    largest = min([0, *[v["delta"] for v in updates]])
    return dict(
        original=sum(base.net),
        overlay=sum(test.net),
        direct=extra,
        total=total,
        net_by_product=diff,
        changes=updates,
        largest_loss=largest,
        without_largest=total - largest,
    )


def evaluate(check=False):
    t = build()
    plan = read(OUT)
    records = {}
    rows = []
    for k in plan["eligible"]:
        report = records[k] = {}
        for y in YEARS:
            report[str(y)] = {}
            for c in BOTH:
                d = changes(t, k, y, c, plan["details"][k][str(y)][c])
                report[str(y)][c] = d
                rows.extend(dict(proposal=k, restart=y, cost=c, **v) for v in d["changes"])
    publish(LEDGER, records, check)
    if rows:
        publish(TABLE, content(rows), check)
    print("Reconciled", len(rows), "changes of incumbent trades")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--verify", action="store_true")
    evaluate(p.parse_args().verify)
