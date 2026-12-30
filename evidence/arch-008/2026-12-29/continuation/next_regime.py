"""Chronological copper diagnostics on the original entries and on independently rebooked variants."""

from __future__ import annotations
from collections import Counter
import argparse
from next_rules import HERE, BOTH, CU, DAYS, SPECS, BY_PRODUCT, EXITS, publish, require
from next_book import build
from next_eval import run, schedule
from next_paths import market, GUARDS, flatten
from next_audit import ticket, context
from next_overlap import stamp
from quality_book import settle
from protect_labels import content

OUT = HERE / "copper.json"
REGIMES = HERE / "copper-regimes.csv"
FIXED = HERE / "copper-same-entries.csv"
DECISIONS = HERE / "copper-reviews.csv"
GAPS = HERE / "copper-gaps.csv"


def labels(z):
    side = z["c05"]
    require(side in (-1, 1), "ORIGINAL_SIGNAL")
    return [
        "all",
        "directional" if z["efficient"] else "range",
        "weekly" if z["week"] == z["average"] == side else "other",
        "align" if side == z["trend"] else "against_or_flat",
        "long" if side > 0 else "short",
        "range_break"
        if not z["efficient"] and z["nightbreak"] == side
        else "range_inside"
        if not z["efficient"]
        else "directional_all",
    ]


def describe(t, w, b):
    groups = {}
    for e in w.slots:
        for tag in labels(t.regimes[e.i]):
            groups.setdefault(tag, [[], []])[0].append(e)
    for o in b.orders:
        for tag in labels(t.regimes[o.signal.i]):
            groups[tag][1].append(o)
    result = {}
    for tag, (signals, orders) in groups.items():
        rows = [ticket(o) for o in orders]
        v = context(rows)
        cash = [0] * len(b.days)
        for o in orders:
            for i, n in enumerate(o.priced.pnl, o.begin):
                cash[i] += n
        dollars = high = dd = 0
        annual = Counter()
        for day, n in zip(b.days, cash, strict=True):
            dollars += n
            high = max(high, dollars)
            dd = max(dd, high - dollars)
            annual[day[:4]] += n
        require(sum(cash) == v["net"] == sum(annual.values()), "REGIME_MARKS")
        gaps = [n for o in orders for _, n, _ in o.leg.carry]
        require(sum(gaps) == v["gap_net"], "UNCAPPED")
        v.update(
            signals=len(signals),
            dd=dd,
            annual=dict(annual),
            best=max([0, *[r["net"] for r in rows]]),
            ex1=v["net"] - max([0, *[r["net"] for r in rows]]),
            worst_gap=min([0, *gaps]),
            largest_gap=max([0, *gaps]),
            double_adverse=v["net"] + v["unfavorable"],
            gap_losses=sum(x < 0 for x in gaps),
            gap_stops=sum(bool(o.leg.gap) for o in orders),
        )
        result[tag] = v
    for pair in (("range", "directional"), ("align", "against_or_flat"), ("weekly", "other"), ("long", "short")):
        for field in ("signals", "net", "trades", "gross", "cost", "gap_net", "night_count"):
            require(result["all"][field] == sum(result.get(k, {}).get(field, 0) for k in pair), "PARTITION")
    require(result["all"]["net"] == sum(b.net) and result["all"]["dd"] == b.metric["dd"], "WHOLE")
    return result


def audit_decisions(t, k, s):
    g = t.paths[s.key]["base"]
    kind = EXITS[SPECS[k]["style"]]["kind"]
    checks = g.get("checks", [])
    review = []
    for n, (at, gross, room, jump, flag) in enumerate(checks):
        date = DAYS[s.i + n]
        require(at == market.minute(date, 870) and g["start"] < at <= g["end"] and room >= 0 and jump >= 0, "REVIEW")
        require(
            kind in GUARDS and flag == int(flatten(kind, gross, t.terms[s.key].friction, g["r"], room, jump, n)),
            "REVIEW_CLOCK",
        )
        if flag:
            require(n == len(checks) - 1 and g["end"] <= at + 15 and g["through"] == date, "FLAT_BEFORE_CLOSE")
        if g["reason"] == "shield":
            require(not flag or g["end"] == at + 15, "ORDER_TIME")
        review.append(
            dict(
                rule=k,
                entry=DAYS[s.i],
                contract=s.month,
                side=s.side,
                decision_time=stamp(at),
                profit=gross,
                stress_friction=t.terms[s.key].friction,
                distance=g["r"],
                stop_room=room,
                adverse_20=jump,
                exit_requested=flag,
                exit_time=stamp(g["end"]),
                reason=g["reason"],
            )
        )
    require(g["reason"] != "shield" or (checks and checks[-1][-1] == 1), "UNSIGNALLED")
    return review


def same_entries(t, a, b, k, c):
    by = {s.i: s for s in t.groups[k]}
    observations = []
    checks = []
    for o in b.orders:
        i = o.signal.i
        candidate = by.get(i)
        leg = None
        base = o.priced.net
        net = 0
        if candidate:
            value = settle(a[k, False], candidate, c, 1)
            require(not isinstance(value, str), "MATCH_OPEN")
            leg, priced = value
            require(
                leg.start == o.leg.start and candidate.side == o.signal.side and candidate.risk == o.risk,
                "EXACT_ORIGIN",
            )
            if c == "stress":
                checks.extend(audit_decisions(t, k, candidate))
            net = priced.net
        observations.append(
            dict(
                case=c,
                rule=k,
                entry=DAYS[i],
                entry_time=stamp(o.leg.start),
                contract=o.signal.month,
                side=o.signal.side,
                efficient=int(t.regimes[i]["efficient"]),
                original=base,
                variant=net,
                difference=net - base,
                end_before=stamp(o.leg.end),
                end_after=stamp(leg.end) if leg else None,
                reason_before=o.leg.reason,
                reason_after=leg.reason if leg else "filtered",
                nights_before=len(o.leg.carry),
                nights_after=len(leg.carry) if leg else 0,
                gap_before=sum(u[1] for u in o.leg.carry),
                gap_after=sum(u[1] for u in leg.carry) if leg else 0,
            )
        )
    return observations, checks


def evaluate(check=False):
    t = build()
    a = schedule(t)
    rows = []
    gaps = []
    comparisons = []
    reviews = []
    result = {}
    for c in BOTH:
        w = a["C05", False]
        base = run(a, "C05", c)
        info = describe(t, w, base)
        for k, v in info.items():
            data = {n: u for n, u in v.items() if n != "annual"}
            rows.append(dict(case=c, group=k, **data, **v["annual"]))
        changes = {}
        result[c] = dict(buckets=info, fixed=changes)
        if c == "stress":
            for o in base.orders:
                for n, (at, delta, room) in enumerate(o.leg.carry, 1):
                    gaps.append(
                        dict(
                            entry=DAYS[o.signal.i],
                            contract=o.signal.month,
                            side=o.signal.side,
                            date=DAYS[o.signal.i + n],
                            open_time=stamp(at),
                            change=delta,
                            stop_room=room,
                            stop_at_open=int(o.leg.gap and at == o.leg.end),
                            efficient=int(t.regimes[o.signal.i]["efficient"]),
                        )
                    )
            require(len(set(v["date"] for v in gaps)) == len(gaps) == info["all"]["night_count"], "DISTINCT")
        for k in BY_PRODUCT[CU]:
            records, checks = same_entries(t, a, base, k, c)
            alt = run(a, k, c)
            fixed = sum(r["variant"] for r in records)
            diff = fixed - sum(base.net)
            require(diff == sum(r["difference"] for r in records), "NO_REBOOKING")
            item = dict(
                trades=sum(r["reason_after"] != "filtered" for r in records),
                before=sum(base.net),
                fixed=fixed,
                delta=diff,
                booked=sum(alt.net),
                reentry=sum(alt.net) - fixed,
                gains=sum(max(0, r["difference"]) for r in records),
                losses=sum(min(0, r["difference"]) for r in records),
                better=sum(r["difference"] > 0 for r in records),
                worse=sum(r["difference"] < 0 for r in records),
                nights=sum(r["nights_after"] for r in records),
                gap=sum(r["gap_after"] for r in records),
                protected=sum(r["reason_after"] == "shield" for r in records),
            )
            if c == "stress":
                item.update(reviewed=len(checks), requested=sum(r["exit_requested"] for r in checks))
            changes[k] = item
            comparisons.extend(records)
            reviews.extend(checks)
    publish(OUT, result, check)
    for f, table in ((FIXED, comparisons), (REGIMES, rows), (DECISIONS, reviews), (GAPS, gaps)):
        publish(f, content(table), check)
    print(
        "Regimes", len(rows), "same entry comparisons", len(comparisons), "decisions", len(reviews), "nights", len(gaps)
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
