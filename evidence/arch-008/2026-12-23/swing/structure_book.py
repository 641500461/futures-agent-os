"""Account checks for the follow-up. The primary account policy and selections cannot be changed by this study."""

from __future__ import annotations
from collections import Counter
from datetime import date
from swing_base import HERE, YEARS, PRODUCTS, CASES, read, publish, require, dates, limit, grid, costs, src
from swing_tape import destination, labels
from swing_book import Account, Fill, price, summary
from swing_paths import Result
from swing_statistics import screening, lower_bound
from fine_collect import OUT, binding, structurefile
from structure_rules import CLOCKS, RULES, VARIANTS

SOURCE = HERE / "structure-input.json.gz"
OUTCOME = HERE / "structure-results.json.gz"
ALL_CASES = (*CASES, "flat")
FLAVORS = {
    "combined": "delay",
    "delay": "delay",
    "shorter": "shorter",
    "longer": "longer",
    "reverse": "reverse",
    "flat": "flat",
}
EXPANDED = 330


def assemble():
    proof = read(OUT / "input.json")
    require(proof == binding(), "STRUCTURE_CHANGED")
    entries = {str(y): read(structurefile(y)) for y in YEARS}
    publish(SOURCE, dict(provenance=proof, years=entries))


def verify_leg(p, data, i, clock, case, risk, v):
    if isinstance(v, str):
        require(v in ("empty", "band"), "UNKNOWN_SKIP")
        return v
    x = Result(*v)
    j = i + len(x.marks) - 1
    d, month = data[i][:2]
    t, active = data[j][:2]
    age = {"shorter": 3, "longer": 7, "flat": 0}.get(case, 5)
    require(d[:4] == t[:4] and i <= j <= i + age and all(data[k][1] == month for k in range(i, j)), "STRUCTURE_MONTH")
    minutes = dates()[1][p][t][1]
    barset = labels(t, minutes, data[j - 1][0])
    expected = src.minute_id(date.fromisoformat(d)) + clock + (10 if case == "delay" else 5)
    require(
        x.start_minute == expected and x.start_minute <= x.end_minute and x.end_minute - x.end_minute % 15 in barset,
        "STRUCTURE_TIMES",
    )
    if x.reason == "roll":
        require(month != active, "STRUCTURE_ROLL")
    if month != active:
        require(x.reason in ("roll", "stop"), "STRUCTURE_OLD")
    if x.reason == "cut":
        require(
            (case == "flat" and x.end_minute == barset[-1] + 10)
            or (case != "flat" and (j == len(data) - 1 or data[j + 1][0][:4] != t[:4]) and x.end_minute >= barset[-1]),
            "STRUCTURE_CUT",
        )
    if x.reason == "time":
        require(j - i == age and case != "flat", "STRUCTURE_TIMEOUT")
    require(x.moves <= j - i and x.bars >= 1 and x.reason in ("roll", "stop", "cut", "time"), "STRUCTURE_EXIT")
    fee, _, shock = costs(p)
    require((x.in_tick, x.out_tick) == (grid(p, d) * fee.mult, grid(p, t) * fee.mult), "STRUCTURE_STEPS")
    require(min(x.opening, x.closing, x.opening2, x.closing2) >= 0 and x.margin > 0 and not x.tie, "STRUCTURE_FEES")
    heavy = (x.opening2 + x.closing2) * shock + 2 * (x.in_tick + x.out_tick) - sum(x.marks)
    require((not x.gap and heavy <= risk) or (x.gap and x.reason == "stop"), "STRUCTURE_BUDGET")
    return x.reason


def verified(p, inputs):
    primary = read(destination(p))
    dateset = inputs["years"]
    data = [v for y in YEARS for v in dateset[str(y)]["receipts"][p]]
    require(
        [(d, s, ready) for d, s, ready, _ in data] == [(d, s, bool(f)) for d, s, f, _, _ in primary],
        "STRUCTURE_ALIGNED",
    )
    counts = {str(y): Counter() for y in YEARS}
    for i, (day, s, ready, signals) in enumerate(data):
        stats = counts[day[:4]]
        if ready:
            stats["windows"] += 3
        else:
            require(not signals, "STRUCTURE_INELIGIBLE")
        keys = [(clock, key) for clock, key, *rest in signals]
        require(
            len(set(keys)) == len(keys) and [x[0] for x in keys] == sorted(x[0] for x in keys), "STRUCTURE_DUPLICATE"
        )
        for clock, key, side, risk, margin, paths in signals:
            stats["setups"] += 1
            require(clock in CLOCKS and key in RULES and side in (-1, 1) and min(risk, margin) > 0, "STRUCTURE_SETUP")
            require(set(paths) == (set(VARIANTS) if risk <= 100000 else set()), "STRUCTURE_CASES")
            if paths:
                stats["within"] += 1
                require(
                    all(
                        (v if isinstance(v, str) else v[1])
                        == (paths["base"] if isinstance(paths["base"], str) else paths["base"][1])
                        for c, v in paths.items()
                        if c != "delay"
                    ),
                    "DIFFERENT_OPEN",
                )
            for variant, leg in paths.items():
                stats[verify_leg(p, data, i, clock, variant, risk, leg)] += 1
    for year, count in counts.items():
        require(dict(count) == dateset[year]["coverage"][p], "STRUCTURE_COUNT")
    return data


def operate(p, records, key, case):
    require(key in RULES and case in ALL_CASES, "STRUCTURE_UNKNOWN")
    days = [r[0] for r in records]
    book = Account(p, "budget", case, days, [0] * len(days))
    until = -1
    attempts = Counter()
    paired = Counter()
    variant = FLAVORS.get(case, "base")
    for i, (day, contract, ready, setups) in enumerate(records):
        status = "occupied" if i <= until else "idle" if ready else "unavailable"
        for clock, item, side, risk, margin, paths in setups:
            if key != item:
                continue
            attempts["signals"] += 1
            if i <= until:
                attempts["occupied"] += 1
                continue
            cap = limit(book.cash)
            if risk > cap or margin > book.cash:
                status = "budget" if risk > cap else "capital"
                attempts[status] += 1
                continue
            result = paths[variant]
            if isinstance(result, str):
                status = result
                attempts[status] += 1
                continue
            leg = Result(*result)
            cost = price(p, leg, case if case != "flat" else "base")
            require(leg.gap or cost.net >= -cap, "UNEXPLAINED_LOSS")
            until = i + len(leg.marks) - 1
            require(not book.orders or book.orders[-1].end < i, "STRUCTURE_OVERLAP")
            book.orders.append(
                Fill(
                    key,
                    side * (-1 if case == "reverse" else 1),
                    contract,
                    i,
                    until,
                    book.cash,
                    cap,
                    risk,
                    margin,
                    leg,
                    cost,
                )
            )
            book.net[i : until + 1] = cost.pnl
            book.cash += cost.net
            attempts["trades"] += 1
            status = "trades"
            if case == "base":
                alternative = Result(*paths["flat"])
                require(leg.start_minute == alternative.start_minute and len(alternative.marks) == 1, "FLAT_OPEN")
                flat = price(p, alternative, "base")
                paired["flat_net"] += flat.net
                paired["increment"] += cost.net - flat.net
                paired["crossed"] += int(until != i)
                paired["long_net" if side == 1 else "short_net"] += cost.net
                paired["better"] += int(cost.net > flat.net)
                paired["worse"] += int(cost.net < flat.net)
                paired["first_day"] += cost.pnl[0]
                paired["after_first_day"] += sum(cost.pnl[1:])
        book.stages[status] += 1
    require(
        len(days) == sum(book.stages.values()) and attempts["signals"] * 2 == sum(attempts.values()),
        "STRUCTURE_FILTERS",
    )
    require(attempts["trades"] == len(book.orders), "STRUCTURE_ENTRIES")
    if case == "base":
        require(
            paired["flat_net"] + paired["increment"]
            == paired["long_net"] + paired["short_net"]
            == paired["first_day"] + paired["after_first_day"]
            == sum(book.net),
            "PAIRED_CASH",
        )
    return book, dict(attempts), dict(paired)


def simultaneous(p, key, values):
    if sum(values) <= 0:
        return []
    out = []
    for width in (10, 20):
        seed = [20261223, 7, PRODUCTS.index(p), list(RULES).index(key), width]
        b = lower_bound(values, width, seed, len(PRODUCTS) * len(RULES))
        extended = lower_bound(values, width, seed, EXPANDED)
        require(extended["low"] == b["low"] and extended["corrected"] <= b["joint"], "JOINT_UNCERTAINTY")
        b["joint"] = extended["corrected"]
        out.append(b)
    return out


def evaluate(p, data, key):
    metrics = {}
    for case in ALL_CASES:
        book, filter_stats, paired = operate(p, data, key, case)
        metrics[case] = summary(book)
        if case == "base":
            base = book
            blockers = filter_stats
            matched = paired
    bounds = simultaneous(p, key, base.net)
    return dict(
        metrics=metrics,
        flow=blockers,
        paired=matched,
        bounds=bounds,
        gate=screening(metrics, "budget", "fixed", bounds),
    ), base
