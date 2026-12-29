"""C05 and Friday with entry-state attribution. Never splice the two executions in one account."""

from __future__ import annotations
import argparse
from collections import Counter
from itertools import accumulate
from reg_rules import HERE, DAYS, FIRST, BOTH, START, read, publish, require, src
from reg_book import STATES, COPPER, LAG, build, schedule, run
from reg_eval import PERIOD, SUMMARY
from next_overlap import stamp
from protect_labels import content

OUT = HERE / "volatility.json"
TABLE = HERE / "copper-states.csv"
DATES = HERE / "copper-signals.csv"


def totals(orders, y):
    # Slice by the *original* entry state. No hypothetical release/reuse of old cash.
    flow = [0] * (len(DAYS) - FIRST[y])
    for o in orders:
        for i, n in enumerate(o.priced.pnl, o.begin):
            flow[i] += n
    top = dd = 0
    for value in accumulate(flow):
        top = max(top, value)
        dd = max(dd, top - value)
    net = sum(flow)
    wins = sorted([o.priced.net for o in orders if o.priced.net > 0], reverse=True)
    require(sum(o.priced.net for o in orders) == net, "LEDGER")
    return dict(
        trades=len(orders),
        net=net,
        dd=dd,
        ex1=net - sum(wins[:1]),
        ex3=net - sum(wins[:3]),
        wins=len(wins),
        gaps=sum(o.leg.gap for o in orders),
        longs=sum(o.side > 0 for o in orders),
        long_net=sum(o.priced.net for o in orders if o.side > 0),
        yearly={str(q): sum(o.priced.net for o in orders if int(DAYS[o.signal.i][:4]) == q) for q in range(y, 2027)},
    )


def attributes(proposal, base, alt, classes, y):
    left = {s.i: base[s.i] for s in proposal if s.i in base}
    right = {s.i: alt[s.i] for s in proposal if s.i in alt}
    pairs = sorted(left.keys() & right.keys())
    changes = [right[i].priced.net - left[i].priced.net for i in pairs]
    for i in pairs:
        a, b = left[i], right[i]
        require(
            a.leg.start == b.leg.start
            and a.signal.month == b.signal.month
            and a.signal.side == b.signal.side
            and a.quantity == b.quantity == 1
            and b.leg.end <= a.leg.end,
            "FIXED_ENTRY",
        )
    lost = sum(left[i].priced.net for i in left.keys() - right.keys())
    new = sum(right[i].priced.net for i in right.keys() - left.keys())
    before = totals(list(left.values()), y)
    after = totals(list(right.values()), y)
    delta = after["net"] - before["net"]
    require(delta == new - lost + sum(changes), "PAIRS")
    return dict(
        proposals=len(proposal),
        c05=before,
        friday=after,
        delta=delta,
        matched=len(pairs),
        same_entry=sum(changes),
        changed=sum(left[i].leg.end != right[i].leg.end for i in pairs),
        helped=sum(v > 0 for v in changes),
        hurt=sum(v < 0 for v in changes),
        matched_ex1=sum(changes) - max([0] + changes),
        lost=len(left) - len(pairs),
        lost_net=lost,
        released=len(right) - len(pairs),
        released_net=new,
        active_dates=classes,
    )


def evaluate(check=False):
    t = build()
    a = schedule(t)
    signals = t.groups["C05"]
    require(
        [(s.i, s.p, s.month, s.cut, s.side, s.risk, s.reserve) for s in signals]
        == [(s.i, s.p, s.month, s.cut, s.side, s.risk, s.reserve) for s in t.groups["audit-F"]],
        "SAME_INPUTS",
    )
    result = {}
    details = []
    rows = []
    pace = src.Pacer()
    ref = read(SUMMARY)["accounts"]
    for y in PERIOD:
        part = result[str(y)] = {}
        dates = [s for s in signals if s.i >= FIRST[y]]
        for c in (*BOTH, *LAG):
            arms = []
            journal = []
            for k in COPPER:
                reasons = []
                b = run(a, k, c, y, journal=reasons)
                require(b.cash == START + sum(b.net) and len(reasons) == len(dates), "PROPOSALS")
                arms.append({o.signal.i: o for o in b.orders})
                journal.append({s.i: (code, cap) for s, _, cap, *_, code in reasons})
            groups = part[c] = {}
            for axis, values in STATES.items():
                for rank, key in enumerate(values, -1):
                    subset = [s for s in dates if t.copper[s.i][axis] == rank]
                    classes = sum(i >= FIRST[y] and v[axis] == rank for i, v in t.copper.items())
                    attribution = groups[key] = attributes(subset, *arms, classes, y)
                    require(classes >= len(subset), "STATE_DATES")
                    for j, k in enumerate(COPPER):
                        label = k + "-" + key
                        name = "c05" if j == 0 else "friday"
                        order = run(a, label, c, y)
                        u = attribution[name]
                        if c in BOTH:
                            require(sum(order.net) == ref[label]["baseline"][str(y)][c]["net"], "STATE_NET")
                        rows.append(
                            dict(
                                axis=axis,
                                group=key,
                                restart=y,
                                cost=c,
                                rule=k,
                                ready=classes,
                                signals=len(subset),
                                original_fills=u["trades"],
                                original_net=u["net"],
                                original_ex1=u["ex1"],
                                original_dd=u["dd"],
                                rebook_fills=len(order.orders),
                                rebook_net=sum(order.net),
                                rebook_dd=order.metric["dd"],
                                rebook_ex1=order.metric["ex1"],
                                rebook_breach=order.metric["breach"],
                            )
                        )
                for label, original in zip(("c05", "friday"), arms, strict=True):
                    require(
                        sum(groups[g][label]["net"] for g in values) == sum(o.priced.net for o in original.values())
                        and sum(groups[g][label]["trades"] for g in values) == len(original),
                        "ADDITIVE",
                    )
            groups["all"] = attributes(dates, *arms, sum(i >= FIRST[y] for i in t.copper), y)
            if c in BOTH:
                for s in dates:
                    z = t.copper[s.i]
                    row = dict(
                        restart=y,
                        cost=c,
                        day=DAYS[s.i],
                        contract=s.month,
                        side=s.side,
                        rank=z["rank"],
                        **{axis: labels[z[axis] + 1] for axis, labels in STATES.items()},
                        initial_risk=s.risk,
                    )
                    for name, orders, log in zip(("c05", "friday"), arms, journal, strict=True):
                        o = orders.get(s.i)
                        for field, value in dict(
                            status=log[s.i][0],
                            cap=log[s.i][1],
                            open=stamp(o.leg.start) if o else None,
                            exit=stamp(o.leg.end) if o else None,
                            reason=o.leg.reason if o else None,
                            net=o.priced.net if o else 0,
                            gap=o.leg.gap if o else None,
                        ).items():
                            row[name + "_" + field] = value
                    row["change"] = row["friday_net"] - row["c05_net"]
                    details.append(row)
            pace.pace()
    publish(OUT, result, check)
    publish(TABLE, content(rows), check)
    publish(DATES, content(details), check)
    print("Copper", len(signals), "signals", len(rows), "attributions", Counter(v["level"] for v in t.copper.values()))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
