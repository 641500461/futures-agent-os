"""Stress reserve without changing stop execution. Diagnostic only, no new market read or strategy."""

from __future__ import annotations
import argparse
from dataclasses import replace

from reg_rules import HERE, DAYS, BOTH, PP, require, read, publish, src, source
from reg_book import LONGS, build, view, stats
from reg_scale import OUT as PAIR
from reg_lots import execute, METHODS, allocation
from reg_eval import CASH, PERIOD
from reg_family import OUT as FAMILY, pool, key
from protect_labels import content
from next_overlap import stamp

CONFIG = read(HERE / "gap-plan.json")
BPS = CONFIG["extra_bps"]
TABLE = HERE / "pp-gap.csv"
CASES = HERE / "pp-gap-event.csv"
OUT = HERE / "gap-result.json"
require(BPS == [0, 100, 200] and source.market.costs(PP)[1] == 2000 and not CONFIG["promotion_eligible"], "PP_STRESS")


def buffer(s, bps):
    require(s.p == PP and bps in BPS, "SCOPE")
    if s.k == "AV" or bps == 0:
        return s
    require(s.side == 1 and s.k in LONGS, "LONG")
    scale = 2000 * s.tick
    ticks = (s.reserve * bps + scale - 1) // scale
    extra = ticks * s.tick
    require((extra - s.tick) * 2000 < s.reserve * bps <= extra * 2000, "CEIL")
    return replace(s, risk=s.risk + extra)


def cohorts(t):
    for code in LONGS:
        yield code, t.groups[code]
    yield "PP", pool(t, PP, "")[0]


def original(ref, name, method, period, c):
    core, paired, broad = ref
    if name in ("PP", "AV+PP"):
        return broad[key(PP, method, name.startswith("AV+"))][period][c]
    return (core[name] if method == "unit" else paired[name + "." + method])[period][c]


def compare(b, before):
    x = {o.signal.key: o for o in before.orders}
    y = {o.signal.key: o for o in b.orders}
    shared = x.keys() & y.keys()
    reward = sum(y[k].priced.net - x[k].priced.net for k in shared)
    added = sum(y[k].priced.net for k in y.keys() - shared)
    lost = sum(x[k].priced.net for k in x.keys() - shared)
    require(sum(b.net) - sum(before.net) == reward + added - lost, "CHANGES")
    return dict(
        fewer_lots=sum(y[k].quantity < x[k].quantity for k in shared),
        lost=len(x.keys() - shared),
        added=len(y.keys() - shared),
        same_entries=reward,
        displaced_net=added - lost,
        delta=sum(b.net) - sum(before.net),
    )


def evaluate(check=False):
    t = build()
    ref = (read(CASH)["accounts"], read(PAIR)["accounts"], read(FAMILY)["books"])
    pace = src.Pacer()
    rows, trace = [], []
    violations = set()
    for root, signals in cohorts(t):
        for joint in (False, True):
            name = ("AV+" if joint else "") + root
            all_orders = list(signals) + (list(t.groups["AV"]) if joint else [])
            w = {bps: view(t, events=[buffer(s, bps) for s in all_orders]) for bps in BPS}
            lookup = {s.key: s for s in all_orders}
            for y, period in PERIOD.items():
                for c in BOTH:
                    for how in METHODS:
                        base = None
                        for bps in BPS:
                            b = execute(t, w[bps], how, c, y)
                            m = stats(b)
                            if bps == 0:
                                base = b
                                old = original(ref, name, how, period, c)
                                require(
                                    all(
                                        old[k] == m[k]
                                        for k in ("annual", "net", "counts", "ex3", "safe", "dd", "trades")
                                    ),
                                    "ZERO",
                                )
                            over = [o for o in b.orders if -o.priced.net > o.cap]
                            for o in over:
                                violations.add((o.signal.month, DAYS[o.signal.i], o.leg.through))
                            for o in b.orders:
                                sig = lookup[o.signal.key]
                                cap, n, _ = allocation(sig, o.before, how)
                                require(cap == o.cap and o.quantity <= n and o.risk <= cap, "NO_HIGHER")
                            records = [o for o in b.orders if o.signal.k != "AV"]
                            rows.append(
                                dict(
                                    account=name,
                                    method=how,
                                    restart=y,
                                    cost=c,
                                    bps=bps,
                                    trades=len(b.orders),
                                    long_trades=len(records),
                                    two=sum(o.quantity == 2 for o in b.orders),
                                    budget=b.flow["budget"],
                                    net=m["net"],
                                    dd=m["dd"],
                                    ex3=m["ex3"],
                                    safe=m["safe"],
                                    breach=len(over),
                                    excess=sum(-o.priced.net - o.cap for o in over),
                                    peak_risk=max((o.risk for o in b.orders), default=0),
                                    **compare(b, base),
                                )
                            )
                            if y <= 2025 and root in ("PP", "PL1"):
                                day = DAYS.index("2025-04-02")
                                hit = next((o for o in b.orders if o.signal.i == day and o.signal.k == "PL1"), None)
                                original_signal = next(s for s in all_orders if s.i == day and s.k == "PL1")
                                trace.append(
                                    dict(
                                        account=name,
                                        method=how,
                                        restart=y,
                                        cost=c,
                                        bps=bps,
                                        signal=DAYS[day],
                                        contract=original_signal.month,
                                        extra=buffer(original_signal, bps).risk - original_signal.risk,
                                        lots=hit.quantity if hit else 0,
                                        cap=hit.cap if hit else None,
                                        risk=hit.risk if hit else None,
                                        net=hit.priced.net if hit else None,
                                        gap=hit.leg.gap if hit else None,
                                        exit_time=stamp(hit.leg.end) if hit else None,
                                        excess=max(0, -hit.priced.net - hit.cap) if hit else None,
                                    )
                                )
                pace.pace()
    require(len(rows) == 9 * 2 * 4 * 3 * 2 * 3 and len(trace) == 2 * 2 * 4 * 3 * 2 * 3, "COUNTS")
    publish(TABLE, content(rows), check)
    publish(CASES, content(trace), check)
    publish(
        OUT,
        dict(
            books=len(rows),
            zero=len(rows) // 3,
            over_budget_contract_dates=[list(i) for i in sorted(violations)],
            promotion_eligible=False,
        ),
        check,
    )
    print("PP reserved gap", len(rows), "over-budget contract/date count", len(violations))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
