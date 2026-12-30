"""Rebuild every historical Friday from the archived 15m marks, with all later cash flows removed."""

from __future__ import annotations
from collections import Counter
from datetime import date, timedelta
from bisect import bisect_right
from itertools import accumulate
from types import SimpleNamespace
import argparse
from cashbook import TRACK, operate, track
from market_scope import HERE, PRODUCTS, minute, src, publish, read, require
from specialized_eval import archive_series, TARGET
from specialized_rules import studies
from specialized_tables import money, save_table
from week_changes import difference
from weekly_distribution import friday


def truncate(path, length, last):
    if isinstance(path, str) or len(path["marks"]) <= length:
        return path
    require(length > 0 and path["through"] > last, "FUTURE_MARK")
    costs = [[a, 0, u, 0, t, 0, s] for a, _, u, _, t, _, s in path["costs"]]
    return dict(
        start=path["start"],
        end=minute(last, 900),
        reason="open",
        gap=0,
        tie=0,
        thin=0,
        through=last,
        costs=costs,
        marks=path["marks"][:length],
    )


def open_row(row, length, last):
    events = {}
    for p, table in row["events"].items():
        records = {}
        for k, e in table.items():
            if e:
                e = dict(e, paths={n: truncate(e["paths"][n], length, last) for n in ("base", "delay")})
            records[k] = e
        events[p] = records
    return dict(day=row["day"], events=events)


def independently(data):
    raw = read(TARGET)
    result = {}
    for p in PRODUCTS:
        for s in studies(p, True):
            entry = raw["controls"][p] if s.kind == "prior" else raw["fixed"][p]["budget"][s.key]
            table = {}
            for case in TRACK:
                book = operate(data, p, s.key, case=case)
                require(book.metric == entry["metrics"][case], "HISTORY_REPLAY")
                table[case] = SimpleNamespace(
                    starts=[o.begin for o in book.orders],
                    exits=[o.end for o in book.orders],
                    net=list(accumulate(book.net, initial=0)),
                    closed=list(accumulate((o.priced.net for o in book.orders), initial=0)),
                    charges=list(accumulate((o.priced.fee_in + o.priced.slip_in for o in book.orders), initial=0)),
                    exit_charges=list(
                        accumulate((o.priced.fee_out + o.priced.slip_out for o in book.orders), initial=0)
                    ),
                )
            result[p + "/" + s.key] = table
    return result


def check_end(a, reference, stop):
    n = bisect_right(reference.starts, stop - 1)
    m = bisect_right(reference.exits, stop - 1)
    require((n, m) == (a["opened"], a["closed"]), "WEEKLY_ORDERS")
    require(a["net"] == reference.net[stop] and a["realized"] == reference.closed[m], "WEEKLY_AMOUNT")
    require(a["costs"] == reference.charges[n] + reference.exit_charges[m], "UNPAID_COST")
    require(a["mark"] == reference.net[stop] - reference.closed[m], "WEEKLY_MARK")


def run(check=False):
    src_pace = src.Pacer()
    raw, _ = archive_series()
    reference = independently(raw)
    days = [r["day"] for r in raw]
    data = [open_row(row, len(raw) - n, days[-1]) for n, row in enumerate(raw)]
    horizon = max(
        len(path["marks"])
        for row in data
        for t in row["events"].values()
        for e in t.values()
        if e
        for path in e["paths"].values()
        if isinstance(path, dict)
    )
    current = friday(days[0])
    until = date.fromisoformat(days[-1])
    prior_stop = 0
    previous = {}
    summary = Counter()
    rows = []
    while current <= until:
        stop = bisect_right(days, current.isoformat())
        added = days[prior_stop:stop]
        start = max(stop - horizon + 1, 0)
        subset = data[:start] + [open_row(data[j], stop - j, days[stop - 1]) for j in range(start, stop)]
        observed = track(subset)
        flags = Counter()
        for name, group in observed.items():
            for case, a in group.items():
                check_end(a, reference[name][case], stop)
                delta = difference(a, previous.get(name, {}).get(case, {}), added)
                flags["comparisons"] += 1
                if case == "base":
                    flags["new"] += delta["opened"]
                    flags["closed"] += delta["closed"]
                    flags["open"] += int(bool(a["open_from"]))
                    flags["signals"] += delta["signals"]
                    flags["breaches"] += delta["breach"]
                    flags["costs"] += delta["fee"] + delta["slip"]
        require(flags["comparisons"] == 72 * 4, "ALL_VARIANTS")
        rows.append(
            [
                current.isoformat(),
                len(added),
                stop,
                flags["comparisons"],
                flags["signals"],
                flags["new"],
                flags["closed"],
                flags["open"],
                flags["breaches"],
                money(flags["costs"]),
                *[money(observed[k]["base"]["net"]) for k in ("DCE.pp/band", "DCE.c/retake")],
            ]
        )
        summary.update(
            weeks=1,
            empty=int(not added),
            with_hold=int(bool(flags["open"])),
            comparisons=flags["comparisons"],
            days=len(added),
        )
        previous = observed
        prior_stop = stop
        current += timedelta(days=7)
        if len(rows) % 52 == 0:
            src.log("complete historical Fridays", len(rows))
        src_pace.pace()
    info = dict(
        historical=summary,
        through=rows[-1][0],
        scored_forward=0,
        base_cases=72,
        cases_per_policy=4,
        source="Archived derived marks only. No provider reads. No writes to the weekly cursor.",
    )
    publish(HERE / "week-replay.json", info, check)
    save_table(
        "week-replay.csv",
        "周五 本周交易日 累计交易日 账户核对数 基础信号 基础开仓 基础平仓 仍持有 亏损超限 各独立账本费用合计元 旧聚丙烯累计元 旧玉米累计元".split(),
        rows,
        check,
    )
    print(info)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
