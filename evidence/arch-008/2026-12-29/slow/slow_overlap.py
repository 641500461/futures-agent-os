"""Post-hoc overlap and shared seat diagnostics. No output feeds the gate or order management."""

from __future__ import annotations
from collections import Counter, defaultdict
from itertools import groupby
import argparse
from slow_rules import DAYS, HERE, CF, PP, NAMES_BY, BOTH, CASES, FIRST, throttle, require, read, publish, src
from slow_book import FREE, build, view, run, operate, schedule, measured
from slow_eval import PERIOD, SUMMARY
from slow_intraday import risk_record
from protect_labels import content

PLAN = read(HERE / "diagnostics.json")
OUT = HERE / "overlap.json.gz"
EVENTS = HERE / "episodes.csv"
REMOVALS = HERE / "episode-marks.csv"
BOOKS = HERE / "shared-scenarios.csv"
ORDERS = HERE / "shared-orders.csv"
require(
    PLAN["status"] == "POST_HOC_DIAGNOSTIC"
    and PLAN["shared"]["lots"] == 1
    and PLAN["shared"]["years"] == list(PERIOD)
    and not any(PLAN[f] for f in ("change_weekly", "change_strategy", "promotion_eligible")),
    "SCOPE",
)


def components(entries):
    """List of (contract, side, entry minute, exit minute, unique trade key)."""
    items = sorted(entries)
    for _, rows in groupby(items, lambda x: x[:2]):
        group = []
        last = None
        for v in rows:
            require(v[2] <= v[3], "OBSERVED")
            if group and v[2] > last:
                yield group
                group = []
                last = None
            group.append(v)
            last = v[3] if last is None else max(last, v[3])
        if group:
            yield group


def ordered(accounts):
    trades = {}
    items = []
    for k, b in accounts.items():
        for o in b.orders:
            key = (k, o.signal.i)
            require(key not in trades, "ONE_PER_DAY")
            trades[key] = o
            items.append((o.signal.month, o.signal.side, o.leg.start, o.leg.end, key))
    groups = sorted(components(items), key=lambda g: (g[0][2], g[0][0], g[0][1]))
    require(len(trades) == sum(len(g) for g in groups), "OBSERVATIONS")
    for group in groups:
        yield [trades[u[-1]] for u in group]


def without(t, accounts, cost, first, last):
    out = {}
    for k, source in accounts.items():
        slots = t.groups[k]
        retained = [s for s in slots if s.i < first or s.i > last]
        suppressed = len(slots) - len(retained)
        b = operate(view(t, events=retained), cost, 2021) if suppressed else source
        require(not any(first <= o.signal.i <= last for o in b.orders), "NO_ENTRY")
        prior = [o for o in source.orders if o.signal.i < first]
        require(prior == [o for o in b.orders if o.signal.i < first], "UNCHANGED_PREFIX")
        hit = [o for o in source.orders if first <= o.signal.i <= last]
        original = sum(source.net)
        fixed = original - sum(o.priced.net for o in hit)
        net = sum(b.net)
        out[k] = dict(
            suppressed=suppressed,
            original=original,
            exposed=len(hit),
            fixed=fixed,
            rebook=net,
            delta=net - original,
            reassigned=net - fixed,
            remaining=len(b.orders),
        )
    return out


def exposure(t, a, p, cost, reference, tables, pace):
    keys = NAMES_BY[p]
    accounts = {k: run(a, k, cost, 2021) for k in keys}
    for k, b in accounts.items():
        require(sum(b.net) == reference[k]["baseline"]["2021"][cost]["net"], "RECONCILE")
    groups = []
    priority = {}
    for i, orders in enumerate(ordered(accounts)):
        order = orders[0]
        first = min(o.signal.i for o in orders)
        last = max(o.signal.i + len(o.leg.marks) - 1 for o in orders)
        members = sorted(set(o.signal.k for o in orders))
        effects = without(t, accounts, cost, first, last)
        tags = dict(product=p, cost=cost, episode=i)
        trades = []
        amounts = Counter()
        for o in orders:
            require(o.signal.month == order.signal.month and o.signal.side == order.signal.side, "LIKE_RISK")
            amounts[o.signal.k] += o.priced.net
            trades.append(
                dict(
                    rule=o.signal.k,
                    entry=DAYS[o.signal.i],
                    last=DAYS[o.signal.i + len(o.leg.marks) - 1],
                    net=o.priced.net,
                )
            )
        row = dict(
            **tags,
            contract=order.signal.month,
            side=order.signal.side,
            start=DAYS[first],
            end=DAYS[last],
            rules="|".join(members),
            accounts=len(members),
            positions=len(orders),
        )
        groups.append(dict(**row, trades=trades, removal=effects))
        tables[EVENTS].append(row)
        for k, d in effects.items():
            included = k in members
            q = amounts[k] if included else 0
            if included and (k not in priority or q > priority[k]["net"]):
                priority[k] = dict(episode=i, net=q)
            tables[REMOVALS].append(dict(**tags, account=k, included=int(included), component_net=q, **d))
        if i % 7 == 0:
            pace.pace()
    counts = Counter(n for g in groups for n in (g["accounts"],))
    summary = dict(
        groups=len(groups),
        trades=sum(g["positions"] for g in groups),
        common=sum(n for q, n in counts.items() if q > 1),
        shared_trades=sum(g["positions"] for g in groups if g["accounts"] > 1),
        dates=len({o.signal.i for b in accounts.values() for o in b.orders}),
        largest=max(counts, default=0),
        dominant=priority,
    )
    return dict(summary=summary, groups=groups)


def reduce_day(t, events):
    ordered = sorted(events, key=lambda s: s.k)
    first = ordered[0]
    require(len({(s.i, s.month, s.p, s.cut) for s in ordered}) == 1 and first.cut == 600, "SIMULTANEOUS")
    if len({s.side for s in ordered}) > 1:
        return None
    for s in ordered[1:]:
        require(
            (s.tick, s.risk, s.reserve) == (first.tick, first.risk, first.reserve)
            and t.paths[s.key] == t.paths[first.key]
            and t.terms[s.key] == t.terms[first.key],
            "IDENTICAL_ORDER",
        )
    return first


def common(t, p):
    days = defaultdict(list)
    for k in NAMES_BY[p]:
        for s in t.groups[FREE[k]]:
            days[s.i].append(s)
    counts = Counter(votes=sum(map(len, days.values())), days=len(days), conflicts=0, blocked=0)
    confirmed = []
    sources = {}
    for i, signals in sorted(days.items()):
        first = reduce_day(t, signals)
        if first is None:
            counts["conflicts"] += 1
            continue
        if confirmed and not throttle(p, i, confirmed[-1].i):
            counts["blocked"] += 1
            continue
        confirmed.append(first)
        sources[first.i] = sorted(s.k for s in signals)
    counts["submitted"] = len(confirmed)
    require(len(days) == counts["conflicts"] + counts["blocked"] + len(confirmed), "FREQUENCY")
    return confirmed, sources, dict(counts)


def shared(t, p, tables, pace):
    confirmed, sources, facts = common(t, p)
    views = {d: view(t, delay=d, events=confirmed) for d in (True, False)}
    summaries = {}
    for y in PERIOD:
        scenarios = summaries[str(y)] = {}
        for c in CASES:
            w = views[c == "supp_delay"]
            b = operate(w, c, y, check=c in BOTH)
            m = measured(b)
            require(
                m["signals"] == sum(e.i >= FIRST[y] for e in confirmed)
                and all(
                    o.quantity == 1 and o.risk <= o.cap and (p != PP or c == "reverse" or o.signal.side == 1)
                    for o in b.orders
                ),
                "ONE_OR_NONE",
            )
            row = {
                key: m[key]
                for key in (
                    "signals",
                    "trades",
                    "gross",
                    "fee",
                    "slip",
                    "penalty",
                    "net",
                    "dd",
                    "pct",
                    "winrate",
                    "factor",
                    "positive_years",
                    "ex1",
                    "ex3",
                    "safe",
                    "breach",
                    "peak_margin",
                    "peak_risk",
                )
            }
            tags = dict(product=p, restart=y, cost=c)
            tables[BOOKS].append(dict(**tags, **row))
            scenarios[c] = row
            if c not in BOTH:
                continue
            row.update(annual=m["annual"], counts=m["counts"], flow=m["flow"], intraday=risk_record(b, m))
            for o in b.orders:
                i = o.signal.i
                tables[ORDERS].append(
                    dict(
                        **tags,
                        day=DAYS[i],
                        rules="|".join(sources[i]),
                        delivery=o.signal.month,
                        direction=o.signal.side,
                        start=o.leg.start,
                        end=o.leg.end,
                        reason=o.leg.reason,
                        risk=o.risk,
                        cap=o.cap,
                        net=o.priced.net,
                    )
                )
        pace.pace()
    return dict(facts=facts, books=summaries)


def evaluate(check=False):
    ref = read(SUMMARY)["accounts"]
    t = build()
    a = schedule(t)
    tab = defaultdict(list)
    result = {}
    pace = src.Pacer()
    for p in (CF, PP):
        entries = {c: exposure(t, a, p, c, ref, tab, pace) for c in BOTH}
        result[p] = dict(exposure=entries, shared=shared(t, p, tab, pace))
        print(
            "Grouped", p, entries["stress"]["summary"]["groups"], "episodes", result[p]["shared"]["facts"], flush=True
        )
    publish(OUT, result, check)
    for file, rows in tab.items():
        publish(file, content(rows), check)
    print({k.name: len(v) for k, v in tab.items()})


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
