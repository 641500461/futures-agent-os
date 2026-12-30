"""Decompose fixed C05 exits and actual one-seat ledgers. Cash is in fen, time is China civil time."""

from __future__ import annotations
import argparse
from dataclasses import replace
from datetime import date
from itertools import product

from hp_rules import HERE, CU, COPPER, DAYS, BOTH, read, publish, require, src
from hp_book import build, schedule, run
from hp_eval import PERIOD, CASH
from hp_compare import OUT as PAIRS
from next_breaks import archive
from next_overlap import stamp
from quality_book import settle
from reg_attribute import split_hold
from protect_labels import content

CLOCKS = ("audit-F", "FN21", "FN22", "FN00", "C05")
CODES = ("C05", "audit-F", *COPPER)
STEPS = ("to_night", "first_hour", "late_night", "remaining")
OUT = HERE / "copper.json"
FRIDAYS = HERE / "friday-dates.csv"
GAPS = HERE / "friday-gaps.csv"
STOPS = HERE / "stop-history.csv"
FIXED = HERE / "matched-copper.csv"
EXECUTIONS = HERE / "copper-orders.csv"
SUMMARY = HERE / "copper-summary.csv"


def gross(leg):
    return sum(map(sum, leg.marks))


def reprice(a, o, k, c):
    signal = replace(o.signal, k=k)
    leg, money = settle(a[k, False], signal, c, 1)
    require(leg.start == o.leg.start and o.quantity == 1 and leg.r == o.leg.r, "FIX_ENTRY")
    return leg, money


def weekday(t):
    return date.fromisoformat(stamp(t)[:10]).weekday()


def seams(o, series):
    """Keep only actual Friday-evening and weekend seams. Include all weekends, even the second."""
    for day, kind, prev, now, amount, stop in series[o.signal.i]["gaps"]:
        if kind == "exchange" and weekday(prev) == 4:
            name = "night_open" if now - prev == 360 else "no_night"
        elif kind == "morning" and weekday(prev) == 5:
            name = "weekend"
        else:
            continue
        require(o.leg.start < prev < now <= o.leg.end and now % 1440 in (540, 1260), "ORDER")
        yield dict(
            date=DAYS[o.signal.i],
            contract=o.signal.month,
            side=o.signal.side,
            boundary=name,
            exchange_day=day,
            previous=stamp(prev),
            reopened=stamp(now),
            signed_move=amount,
            stop_gap=stop,
        )


def fixed_friday(t, a, o, c):
    """Cash differences of nested decisions on one entry, before any reuse of the seat."""
    amounts = [reprice(a, o, k, c) for k in CLOCKS]
    legs = [x[0] for x in amounts]
    net = [v.net for _, v in amounts]
    times = [v.end for v in legs]
    require(times == sorted(times) and net[-1] == o.priced.net, "CLOCKS")
    if times[0] == times[-1] and net[0] == net[-1]:
        return None
    s = o.signal
    paths = [t.paths[s.i, CU, k]["base"] for k in ("C05", "audit-F")]
    # If a stop occurs within the same 14:45 bar, distinguish its price even at equal timestamps.
    early = legs[0]
    if times[0] < times[-1]:
        v = split_hold(*paths)
        tail, gap, open_time = -v["friday_tail"], -v["next_open"], v["opened"]
    else:
        require(legs[-1].reason == "stop" and early.reason == "calendar", "SAME_BAR_STOP")
        tail, gap, open_time = gross(legs[-1]) - gross(early), 0, ""
    changes = [b - a for a, b in zip(net, net[1:])]
    require(sum(changes) == o.priced.net - net[0], "ATTRIBUTION")
    tagged = t.review[s.i, CU, "audit-F"]["decisions"]
    require(len(tagged) == 1 and tagged[0][0] + 15 == times[0], "FIRST_FRIDAY")
    row = dict(
        date=DAYS[s.i],
        contract=s.month,
        side=s.side,
        cutoff=stamp(times[0]),
        opening=open_time,
        real_night=int(bool(open_time) and open_time[:10] == stamp(times[0])[:10]),
        at_1430=tagged[0][1],
        initial_r=o.leg.r,
        tail_gross=tail,
        open_gap_gross=gap,
        first_cost_delta=(gross(legs[1]) - net[1]) - (gross(early) - net[0]),
        after_open_gross=gross(legs[1]) - gross(early) - tail - gap,
        **dict(zip(STEPS, changes, strict=True)),
        hold_minus_friday=sum(changes),
    )
    require(row["to_night"] == tail + gap + row["after_open_gross"] - row["first_cost_delta"], "EVENING_OPEN")
    for prefix, leg, value in zip(("f", "n21", "n22", "n00", "c05"), legs, net, strict=True):
        row[prefix + "_time"] = stamp(leg.end)
        row[prefix + "_net"] = value
        row[prefix + "_reason"] = leg.reason
    return row


def signal_metrics(t, s, leg, money):
    log = t.review[s.key]
    require(log is not None, "RECORD")
    peak = log["max_closed"]
    fund = gross(leg)
    reached = peak >= leg.r
    require(peak >= 0 and leg.r > 0 and log["stop"] >= -leg.r, "MAXIMUM")
    return dict(
        date=DAYS[s.i],
        contract=s.month,
        side=s.side,
        vol=t.copper[s.i]["level"],
        expansion=t.copper[s.i]["expansion"],
        start=stamp(leg.start),
        end=stamp(leg.end),
        through=leg.through,
        reason=leg.reason,
        gap=leg.gap,
        nights=len(leg.marks) - 1,
        r=leg.r,
        peak_close=peak,
        raised=len(log["updates"]),
        stop_at_exit=log["stop"],
        at_least_r=int(reached),
        gross=fund,
        costs=fund - money.net,
        net=money.net,
        gave_back=max(0, peak - fund) if reached else 0,
        loss_after_r=int(reached and money.net < 0),
        planned=stamp(log["planned"]) if log["planned"] else "",
        decisions=len(log["decisions"]),
    )


def grouped(rows):
    reached = [v for v in rows if v["at_least_r"]]
    return dict(
        trades=len(rows),
        raised=sum(v["raised"] > 0 for v in rows),
        reached=len(reached),
        peak_sum=sum(v["peak_close"] for v in reached),
        gave_back=sum(v["gave_back"] for v in reached),
        negative_after_r=sum(v["loss_after_r"] for v in reached),
        peak_net=sum(v["net"] for v in reached),
        nights=sum(v["nights"] for v in rows),
        stopped=sum(v["reason"] == "stop" for v in rows),
        gaps=sum(v["gap"] for v in rows),
        long_net=sum(v["net"] for v in rows if v["side"] > 0),
        short_net=sum(v["net"] for v in rows if v["side"] < 0),
        **{
            key + "_net": sum(v["net"] for v in rows if v["vol"] == idx)
            for idx, key in enumerate(("low", "mid", "high"), -1)
        },
    )


def segment(v, key):
    values = [row[key] for row in v]
    total = sum(values)
    return dict(
        count=len(values),
        net=total,
        gains=sum(x > 0 for x in values),
        losses=sum(x < 0 for x in values),
        best=max(values, default=0),
        worst=min(values, default=0),
        outside_best=total - max([0, *values]),
        outside_worst=total - min([0, *values]),
        ex2025=sum(r[key] for r in v if not r["date"].startswith("2025")),
    )


def evaluate(check=False):
    t = build()
    a = schedule(t)
    gaps = archive()
    accounts = read(CASH)["accounts"]
    pairs = read(PAIRS)
    fridays, chronology, changes, matched, actual, summary = [], [], [], [], [], []
    result = {}
    pace = src.Pacer()
    for y, c in product(PERIOD, BOTH):
        base = run(a, "C05", c, y)
        header = dict(restart=y, cost=c)
        rows = [v for o in base.orders if (v := fixed_friday(t, a, o, c))]
        parts = [g for o in base.orders for g in seams(o, gaps)]
        fridays.extend(dict(**header, **r) for r in rows)
        chronology.extend(dict(**header, **r) for r in parts)
        benchmark = pairs["baseline"]["audit-F"][str(y)][c]["row"]
        require(sum(r["hold_minus_friday"] for r in rows) == -benchmark["same_entries"], "FRIDAY")
        result.setdefault(str(y), {})[c] = dict(
            stages={
                k: segment(rows, k)
                for k in (*STEPS, "hold_minus_friday", "tail_gross", "open_gap_gross", "first_cost_delta")
            },
            gaps={
                k: segment([v for v in parts if v["boundary"] == k], "signed_move")
                for k in ("night_open", "weekend", "no_night")
            },
            total_fridays=len(rows),
            first_open=sum(v["real_night"] for v in rows),
        )
        for k in CODES:
            book = run(a, k, c, y)
            key = dict(**header, account=k)
            own = []
            for o in book.orders:
                s = o.signal
                info = signal_metrics(t, s, o.leg, o.priced)
                own.append(info)
                actual.append(dict(**key, **info))
                if y == 2021 and c == "base":
                    for when, at, previous, current, marked, atr in t.review[s.key]["updates"]:
                        require(o.leg.start < when <= o.leg.end and previous < current, "EFFECTIVE_STOP")
                        changes.append(
                            dict(
                                account=k,
                                date=DAYS[s.i],
                                contract=s.month,
                                at=at,
                                known=stamp(when),
                                previous=previous,
                                current=current,
                                close=marked,
                                atr5=atr,
                            )
                        )
            fixed = []
            for o in base.orders:
                leg, value = reprice(a, o, k, c)
                info = signal_metrics(t, replace(o.signal, k=k), leg, value)
                fixed.append(info)
                matched.append(
                    dict(**key, **info, c05_net=o.priced.net, c05_end=stamp(o.leg.end), delta=value.net - o.priced.net)
                )
            prior = accounts[k][PERIOD[y]][c]
            booked = sum(row["net"] for row in own)
            require(booked == prior["net"] and len(own) == prior["trades"], "CONTROL")
            same = sum(v["net"] for v in fixed) - sum(base.net)
            delta = booked - sum(base.net)
            if k != "C05":
                r = pairs["baseline" if k == "audit-F" else "c05"][k][str(y)][c]["row"]
                require((delta, same, delta - same) == (r["delta"], r["same_entries"], r["queue"]), "FIXED_EFFECT")
            old_peak = {o.signal.i for o in base.orders if t.review[o.signal.key]["max_closed"] >= o.leg.r}
            on_peak = [
                v["net"] - o.priced.net for o, v in zip(base.orders, fixed, strict=True) if o.signal.i in old_peak
            ]
            summary.append(
                dict(
                    **key,
                    net=booked,
                    dd=prior["dd"],
                    **grouped(own),
                    delta=delta,
                    same_entries=same,
                    queue=delta - same,
                    c05_reached=len(old_peak),
                    on_old_reached=sum(on_peak),
                    on_old_others=same - sum(on_peak),
                    improved_on_old=sum(v > 0 for v in on_peak),
                    worse_on_old=sum(v < 0 for v in on_peak),
                )
            )
            pace.pace()
    require(len(summary) == len(PERIOD) * len(BOTH) * len(CODES), "ALL")
    for path, data in (
        (FRIDAYS, fridays),
        (GAPS, chronology),
        (STOPS, changes),
        (FIXED, matched),
        (EXECUTIONS, actual),
        (SUMMARY, summary),
    ):
        publish(path, content(data), check)
    publish(OUT, result, check)
    print(
        "Friday exits, gaps, tightened prices, constant and actual entries",
        *(len(v) for v in (fridays, chronology, changes, matched, actual)),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
