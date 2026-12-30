"""Rebook unchanged C05 signals under calendar-only exit diagnostics. Not an eligibility test."""

from __future__ import annotations
from dataclasses import replace
import argparse
from next_rules import HERE, BOTH, DAYS, read, require, publish, src
from next_book import build, add, view, operate, stats, LAG
from next_compare import decompose
from next_overlap import stamp
from next_breaks import CODES, archive
from next_regime import OUT as COPPER
from quality_book import settle
from protect_labels import content

OUT = HERE / "reopening.json"
TABLE = HERE / "reopening.csv"
GAPS = HERE / "copper-sessions.csv"
TRADES = HERE / "calendar-effects.csv"
YEARS = (2021, 2023, 2024, 2025)
LABELS = ("C05", *CODES)
COSTS = (*BOTH, *LAG)


def calendars(t, saved):
    q = {"C05": view(t, ["C05"])}
    by = {}
    for k in CODES:
        group = []
        for s in t.groups["C05"]:
            signal = replace(s, k="audit-" + k)
            prices = {**t.paths[s.key], **saved[s.i]["paths"].get(k, {})}
            add(t, signal, prices, t.terms[s.key])
            group.append(signal)
            by[k, s.i] = signal
        q[k] = view(t, events=group)
    return q, by


def solve(w, c, y):
    return operate(w, c, y, last=2024 if y == 2024 else None, check=c in BOTH)


def session_log(saved, b):
    events = []
    for o in b.orders:
        for day, group, end, t, amount, stop in saved[o.signal.i]["gaps"]:
            events.append(
                dict(
                    entry=DAYS[o.signal.i],
                    contract=o.signal.month,
                    side=o.signal.side,
                    exchange_day=day,
                    kind=group,
                    close=stamp(end),
                    reopen=stamp(t),
                    minutes=t - end,
                    longer_than_day=t - end > 1440,
                    delta=amount,
                    stop_at_open=stop,
                    order_net=o.priced.net,
                )
            )
    require(len(set(v["reopen"] for v in events)) == len(events), "UNIQUE_OPEN")
    return events


def describe(events):
    def aggregate(rows):
        cash = [r["delta"] for r in rows]
        return dict(
            n=len(rows),
            net=sum(cash),
            positive=sum(x > 0 for x in cash),
            favorable=sum(x for x in cash if x > 0),
            unfavorable=sum(x for x in cash if x < 0),
            lowest=min([0, *cash]),
            highest=max([0, *cash]),
            stop=sum(x["stop_at_open"] for x in rows),
        )

    result = {k: aggregate([r for r in events if r["kind"] == k]) for k in ("exchange", "morning", "recess")}
    result["total"] = aggregate(events)
    result["long"] = aggregate([u for u in events if u["longer_than_day"]])
    result["ordinary"] = aggregate([u for u in events if not u["longer_than_day"]])
    result["overnight"] = aggregate([u for u in events if u["kind"] != "recess"])
    require(
        result["total"]["net"]
        == result["long"]["net"] + result["ordinary"]["net"]
        == result["overnight"]["net"] + result["recess"]["net"],
        "SESSION_SPLIT",
    )
    return result


def report(b):
    m = stats(b)
    gross = sum(sum(row[0] for row in o.leg.marks) for o in b.orders)
    fee = sum(o.priced.fee_in + o.priced.fee_out for o in b.orders)
    slip = sum(o.priced.slip_in + o.priced.slip_out for o in b.orders)
    tick = sum(o.signal.tick + o.leg.costs[0][5] for o in b.orders)
    require(m["net"] == gross - fee - slip and all(o.quantity == 1 for o in b.orders), "COSTS")
    m.update(
        gross=gross,
        fee=fee,
        slip=slip,
        extra_tick=m["net"] - tick,
        ex2024=m["net"] - m["annual"].get("2024", 0),
        calendar=sum(o.leg.reason == "calendar" for o in b.orders),
        stops=sum(o.leg.reason == "stop" for o in b.orders),
        nights=sum(o.end - o.begin for o in b.orders),
        breach=sum(-o.priced.net > o.cap for o in b.orders),
    )
    return m


def impacts(b, alt, q, by, k, c):
    rows = []
    for o in b.orders:
        s = by[k, o.signal.i]
        leg, p = settle(q[k], s, c, 1)
        require(leg.start == o.leg.start and leg.end <= o.leg.end, "CONSTANT_ENTRY")
        if leg.reason != "calendar":
            require(leg == o.leg and p == o.priced, "UNCHANGED_PATH")
            continue
        rows.append(
            dict(
                code=k,
                case=c,
                entry=DAYS[s.i],
                side=s.side,
                contract=s.month,
                original_exit=stamp(o.leg.end),
                calendar_exit=stamp(leg.end),
                original=o.priced.net,
                changed=p.net,
                delta=p.net - o.priced.net,
            )
        )
    fixed = sum(v["delta"] for v in rows)
    difference = decompose(b, alt, k, True)
    delta = sum(alt.net) - sum(b.net)
    leaves = [delta - r["delta"] for r in rows]
    return dict(
        fixed=fixed,
        released=delta - fixed,
        delta=delta,
        changes=difference,
        improved=sum(v["delta"] > 0 for v in rows),
        hurt=sum(v["delta"] < 0 for v in rows),
        fixed_ex_best=fixed - max([0, *[r["delta"] for r in rows]]),
        smallest_residual=min(leaves, default=delta),
    ), rows


def evaluate(check=False):
    t = build()
    saved = archive()
    q, by = calendars(t, saved)
    ref = read(COPPER)
    observations = []
    schedule = []
    table = []
    result = {}
    pace = src.Pacer()
    for y in YEARS:
        section = result[str(y)] = {}
        for c in COSTS:
            b = solve(q["C05"], c, y)
            full = report(b)
            rows = section[c] = {"C05": full}
            for k in CODES:
                alt = solve(q[k], c, y)
                z = rows[k] = report(alt)
                effect, trades = impacts(b, alt, q, by, k, c)
                z["impact"] = effect
                if y == 2021:
                    schedule.extend(trades)
            if c in BOTH:
                traces = session_log(saved, b)
                if y == 2021:
                    exact = ref[c]["buckets"]["all"]
                    require(full["net"] == exact["net"] and full["trades"] == exact["trades"], "C05")
                    if c == "stress":
                        observations = traces
                full["sessions"] = describe(traces)
                if y == 2021:
                    require(full["sessions"]["exchange"]["net"] == exact["gap_net"], "DAILY_GAPS")
            for k in LABELS:
                row = rows[k]
                table.append(
                    dict(
                        restart=y,
                        case=c,
                        policy=k,
                        **{
                            name: row[name]
                            for name in (
                                "trades",
                                "net",
                                "gross",
                                "fee",
                                "slip",
                                "dd",
                                "ex1",
                                "ex3",
                                "nights",
                                "calendar",
                                "breach",
                                "extra_tick",
                                "safe",
                                "ex2024",
                            )
                        },
                        delta=row["net"] - full["net"],
                        other_years_delta=row["ex2024"] - full["ex2024"],
                        fixed=row.get("impact", {}).get("fixed", 0),
                        rebook=row.get("impact", {}).get("released", 0),
                    )
                )
            pace.pace()
    publish(OUT, dict(accounts=result, eligibility=False, descriptive=True), check)
    for path, items in ((TABLE, table), (GAPS, observations), (TRADES, schedule)):
        publish(path, content(items), check)
    print("Calendar books", len(table), "breaks", len(observations), "same-entry differences", len(schedule))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
