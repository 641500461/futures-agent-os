"""Dynamic PP accounts and matched exits; one-lot controls reconciled to the standard engine."""

from __future__ import annotations
import argparse
from reg_rules import HERE, STARTS, DAYS, CASES, BOTH, require, read, publish, src
from reg_book import LONGS, OVERLAY, build, schedule, run, measured
from reg_lots import METHODS, execute, resolve
from reg_eval import PERIOD, SEAL, SUMMARY, evaluate_gate, later, sample, NOMINAL, DIFF
from next_compare import robust
from next_overlap import stamp
from next_increment import aligned as monthly
from protect_eval import aligned
from protect_labels import content

OUT = HERE / "lots.json.gz"
JOURNAL = HERE / "pp-fills.csv"
CASES_TABLE = HERE / "pp-sizing.csv"
EFFECTS = HERE / "pp-effects.csv"
VERDICT = HERE / "pp-checks.json"


def identity(o):
    return (
        o.signal.key,
        o.quantity,
        o.cap,
        o.before,
        o.risk,
        o.reserve,
        o.begin,
        o.end,
        o.leg.start,
        o.leg.end,
        o.priced,
    )


def same(b, previous):
    require(b.net == previous.net and b.flow == previous.flow and b.shared == previous.shared, "ONE_LOT_EQUAL")
    require(list(map(identity, b.orders)) == list(map(identity, previous.orders)), "UNIT_SETTLEMENT")


def transactions(k, how, c, b):
    for o in b.orders:
        s = o.signal
        for n, (position, u, x) in enumerate(o.parts, 1):
            yield dict(
                account=k,
                method=how,
                cost=c,
                date=DAYS[s.i],
                rule=s.k,
                contract=s.month,
                side=s.side,
                quantity=o.quantity,
                lot=n,
                role=position,
                open=stamp(u.start),
                close=stamp(u.end),
                through=u.through,
                exit=u.reason,
                gap=u.gap,
                tie=u.tie,
                thin=u.thin,
                gross=sum(map(sum, u.marks)),
                fee_in=x.fee_in,
                fee_out=x.fee_out,
                slip_in=x.slip_in,
                slip_out=x.slip_out,
                net=x.net,
                order_cap=o.cap,
                order_risk=o.risk,
                order_reserve=o.reserve,
                cash_before=o.before,
            )


def study(k, how, c, y, b, score, av):
    positions = [o for o in b.orders if o.quantity == 2]
    changed = [o for o in positions if o.parts[0][1].end != o.parts[1][1].end]
    own = [o for o in b.orders if o.signal.k != "AV"]
    direct = sum(o.priced.net for o in own)
    uplift = score["net"] - sum(av.net) if av else None
    additional = sum(o.priced.net for o in b.orders if o.signal.k == "AV") - sum(av.net) if av else None
    weak = monthly(av, b)[0] if av else {}
    require(not av or direct + additional == uplift, "AV_ATTRIBUTION")
    return dict(
        account=k,
        method=how,
        restart=y,
        cost=c,
        **{
            key: score[key]
            for key in (
                "trades",
                "lots",
                "gross",
                "fee",
                "slip",
                "net",
                "dd",
                "pct",
                "factor",
                "winrate",
                "ex1",
                "ex3",
                "after_year",
                "peak_risk",
                "peak_reserve",
                "exceeded_plan",
                "breach",
                "safe",
            )
        },
        intents_two=sum(o.request == 2 for o in b.orders),
        two_lots=len(positions),
        target_one=sum(o.parts[0][0] == "first" and o.parts[0][1].reason == "target" for o in positions),
        different_closes=len(changed),
        separate_days=sum(o.parts[0][1].through != o.parts[1][1].through for o in changed),
        extra_slip=score["extra_slip"],
        new_trades=len(own),
        new_net=direct,
        original_delta=additional,
        versus_av=uplift,
        losing_months=weak.get("losing_months"),
        helped=weak.get("helped"),
        hurt=weak.get("hurt"),
        on_losses=weak.get("on_losses"),
    )


def matched(t, k, y, c, baseline, other, method):
    """Exit effect on all accepted both2 trades, and the remaining selection/position-size effect."""
    fixed = []
    for o in baseline.orders:
        if o.quantity < 2:
            continue
        leg, paid, parts = resolve(t, o.signal, c, 2, method)
        require(leg.start == o.leg.start and leg.end <= o.leg.end, "MATCHED_LIMIT")
        fixed.append(paid.net - o.priced.net)
    d, path = aligned(baseline, other)
    return dict(
        account=k,
        restart=y,
        cost=c,
        method=method,
        prior="both2",
        net_change=d["delta"],
        matched=sum(fixed),
        queue=d["delta"] - sum(fixed),
        paired=len(fixed),
        helped=sum(v > 0 for v in fixed),
        hurt=sum(v < 0 for v in fixed),
        flat=sum(v == 0 for v in fixed),
        ex_best=sum(fixed) - max([0] + fixed),
        ex_best_year=d["after_year"],
        ex3=d["ex3"],
        dd_change=other.metric["dd"] - baseline.metric["dd"],
    ), path


def evaluate(check=False):
    t = build()
    a = schedule(t)
    pace = src.Pacer()
    early = read(SEAL)["lot_controls"]
    main = read(SUMMARY)
    names = (*LONGS, *(OVERLAY[k] for k in LONGS))
    funds = {k + "." + how: {} for k in names for how in METHODS[1:]}
    effects = []
    register = []
    journal = []
    diffs = {}
    reconciled = 0
    for y, label in PERIOD.items():
        levels = {}
        differences = {}
        old = {c: run(a, "AV", c, y) for c in CASES}
        for k in names:
            for c in CASES:
                books = {}
                for how in METHODS:
                    b = books[how] = execute(t, a[k, False], how, c, y)
                    if how == "unit":
                        same(b, run(a, k, c, y))
                        reconciled += 1
                    if c == "partial":
                        require(b.net == books["unit"].net, "PARTIAL")
                    row = measured(b)
                    if how != "unit":
                        key = k + "." + how
                        funds[key].setdefault(label, {})[c] = row
                        if c in BOTH and y in STARTS:
                            levels[key, c] = b.net
                    register.append(study(k, how, c, y, b, row, None if k in LONGS else old[c]))
                    if y == 2021 and c in BOTH:
                        journal.extend(transactions(k, how, c, b))
                for how in ("split", "both1"):
                    impact, path = matched(t, k, y, c, books["both2"], books[how], how)
                    effects.append(impact)
                    if c in BOTH and y in STARTS:
                        differences[k, how, c] = path
                if c in BOTH and y in STARTS:
                    differences[k, "size", c] = aligned(books["unit"], books["both2"])[1]
                    if k not in LONGS:
                        differences[k, "av", c] = aligned(old[c], books["split"])[1]
            pace.pace()
        if levels:
            bounds = sample(levels, NOMINAL, pace)
            for (key, c), v in bounds.items():
                funds[key].setdefault("bounds" if y == 2021 else "recent_bounds", {})[c] = v
            for (k, how, c), bound in sample(differences, DIFF, pace).items():
                diffs.setdefault(k, {}).setdefault(how, {}).setdefault(str(y), {})[c] = bound
        print("Lot accounts", y, len(register), flush=True)
    decisions = {}
    for key, data in funds.items():
        k, how = key.split(".")
        gate = evaluate_gate(data)
        failures = later(data["late"])
        root = k.split("+")[-1]
        misses = early[root + "." + how]["failed"]
        selected = root in main["qualified"] and not misses
        delta = diffs[k].get(how)
        calibrated = bool(delta and all(robust(v) for by in delta.values() for v in by.values()))
        good = all(
            r["matched"] > 0 and r["net_change"] > 0 and r["ex_best"] > 0
            for r in effects
            if r["account"] == k and r["method"] == how and r["cost"] in BOTH
        )
        decisions[key] = dict(
            gate=gate,
            late=failures,
            early=misses,
            standalone=selected,
            adjusted=calibrated,
            consistent=good if delta else None,
            scale_out_supported=bool(
                how == "split" and k in LONGS and selected and not failures and gate["full"] and calibrated and good
            ),
        )
    require(reconciled == len(CASES) * len(PERIOD) * len(names), "CONTROL_COUNT")
    publish(OUT, dict(accounts=funds, changes=diffs, proof=reconciled), check)
    publish(VERDICT, decisions, check)
    publish(JOURNAL, content(journal), check)
    publish(CASES_TABLE, content(register), check)
    publish(EFFECTS, content(effects), check)
    print(
        "PP controls reconciled",
        reconciled,
        "scale-out supported",
        sum(v["scale_out_supported"] for v in decisions.values()),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
