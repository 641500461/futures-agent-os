"""All-root exploratory check. One chronological seat per account, never add the returns of variants."""

from __future__ import annotations
from collections import defaultdict
import argparse

from reg_rules import HERE, ANCHOR, STARTS, DAYS, BOTH, CF, PP, SPECS, EXITS, CASES, publish, read, require, src
from reg_book import MODES, SOURCE, COTTON, LONGS, build, view, operate, measured
from reg_eval import PERIOD, NOMINAL, DIFF, levels, sample, evaluate_gate, later
from reg_scale import execute, matched, METHODS, same, transactions
from next_increment import aligned as monthly
from protect_eval import aligned
from protect_labels import content

OUT = HERE / "families.json.gz"
TABLE = HERE / "families.csv"
FILLS = HERE / "family-orders.csv"
PANEL = HERE / "family-summary.json"
INTENTS = HERE / "family-signals.csv"
PRICING = HERE / "family-pp-lots.csv"
CONTRASTS = HERE / "family-changes.csv"
ARMS = {CF: dict(zip(("raw", "veto", "exit", "joint"), MODES, strict=True)), PP: {m: "" for m in METHODS}}
require(read(HERE / "family-plan.json")["promotion_eligible"] is False, "NO_REOPEN")


def key(p, arm, overlay):
    return ("CF" if p == CF else "PP") + "." + arm + ("+" + ANCHOR[p] if overlay else "")


def rank(s):
    root = SOURCE[s.k]
    return EXITS[SPECS[root]["style"]]["age"], root


def pool(t, p, suffix):
    days = defaultdict(list)
    for k in COTTON if p == CF else LONGS:
        for s in t.groups[k + suffix]:
            days[s.i].append(s)
    chosen = []
    inputs = {}
    for i, items in sorted(days.items()):
        leader = min(items, key=rank)
        require(len({(s.month, s.side, s.p, s.cut, s.tick, s.risk, s.reserve) for s in items}) == 1, "TIE")
        require(leader.p == p and leader.side == (-1 if p == CF else 1) and leader.cut == 600, "UNIVERSE")
        for s in items:
            if rank(s)[0] == rank(leader)[0]:
                require(t.paths[s.key] == t.paths[leader.key], "EQUAL_PATH")
        chosen.append(leader)
        inputs[i] = sorted(s.k for s in items)
    return chosen, inputs


def assemble(t):
    calendars = {}
    sources = {}
    details = []
    for p, arms in ARMS.items():
        for arm, suffix in arms.items():
            values, proposals = pool(t, p, suffix)
            sources[p, arm] = proposals
            if p == CF:
                expected = set(sources[p, "raw"])
                vetoes = set().union(*(t.vetoed[k + "V"] for k in COTTON))
                require(set(proposals) == (expected - vetoes if "V" in suffix else expected), "VETO_DAY")
            for s in values:
                details.append(
                    dict(
                        product=p,
                        arm=arm,
                        day=DAYS[s.i],
                        contract=s.month,
                        selected=s.k,
                        age=rank(s)[0],
                        votes="|".join(proposals[s.i]),
                        risk=s.risk,
                        reserve=s.reserve,
                    )
                )
            for incumbent in (False, True):
                members = values + (list(t.groups[ANCHOR[p]]) if incumbent else [])
                calendars[p, arm, incumbent] = [view(t, events=members, delay=d) for d in (False, True)]
    return calendars, sources, details


def changes(old, new):
    d, _ = aligned(old, new)
    m, _ = monthly(old, new)
    return dict(
        delta=d["delta"],
        dd_change=new.metric["dd"] - old.metric["dd"],
        gross=d["gross"],
        costs=d["costs"],
        ex3=d["ex3"],
        ex_year=d["after_year"],
        losing=m["losing_months"],
        on_losses=m["on_losses"],
        helped=m["helped"],
        hurt=m["hurt"],
    )


def one(t, w, p, arm, c, y):
    if p == CF or arm == "unit":
        b = operate(w[c == "supp_delay"], c, y, check=c in BOTH)
        if p == PP:
            same(execute(t, w[0], arm, c, y), b)
        for o in b.orders:
            o.parts = [("runner", o.leg, o.priced)]
        return b
    return execute(t, w[0], arm, c, y)


def fronts(p):
    if p == CF:
        return (("raw", "veto"), ("raw", "exit"), ("raw", "joint"), ("veto", "joint"), ("exit", "joint"))
    return (("unit", "both2"), ("both2", "split"), ("both2", "both1"), ("unit", "split"))


def clean_score(score):
    return {
        k: score[k]
        for k in (
            "trades",
            "lots",
            "signals",
            "gross",
            "fee",
            "slip",
            "net",
            "dd",
            "pct",
            "winrate",
            "factor",
            "ex1",
            "ex3",
            "after_year",
            "breach",
            "safe",
            "peak_risk",
            "peak_reserve",
            "positive_years",
            "multi",
        )
    }


def evaluate(check=False):
    t = build()
    calendars, proposals, intents = assemble(t)
    funds = {}
    metrics = []
    tickets = []
    legs = []
    effects = []
    bounds = {}
    pace = src.Pacer()
    for y, period in PERIOD.items():
        amounts = {}
        changesets = {}
        for p, arms in ARMS.items():
            anchor = ANCHOR[p]
            core = view(t, [anchor])
            for c in CASES:
                prior = operate(core, c, y)
                for overlay in (False, True):
                    books = {}
                    for arm in arms:
                        label = key(p, arm, overlay)
                        b = books[arm] = one(t, calendars[p, arm, overlay], p, arm, c, y)
                        s = measured(b)
                        funds.setdefault(label, {}).setdefault(period, {})[c] = s
                        raw = [o for o in b.orders if o.signal.k != anchor]
                        pnl = sum(o.priced.net for o in raw)
                        other = s["net"] - pnl - (sum(prior.net) if overlay else 0)
                        m, _ = monthly(prior, b) if overlay else ({}, [])
                        require(
                            (overlay and s["net"] - sum(prior.net) == pnl + other) or (not overlay and other == 0),
                            "POOL",
                        )
                        metrics.append(
                            dict(
                                account=label,
                                restart=y,
                                cost=c,
                                **clean_score(s),
                                direct=len(raw),
                                new_net=pnl,
                                old_impact=other,
                                delta=pnl + other if overlay else None,
                                losing=m.get("losing_months"),
                                helped=m.get("helped"),
                                on_losses=m.get("on_losses"),
                            )
                        )
                        if y in STARTS and c in BOTH:
                            amounts[label, c] = b.net
                            if overlay:
                                changesets[anchor, label, c] = aligned(prior, b)[1]
                        if c in BOTH and y == 2021:
                            for o in b.orders:
                                tickets.append(
                                    dict(
                                        account=label,
                                        cost=c,
                                        day=DAYS[o.signal.i],
                                        through=o.leg.through,
                                        k=o.signal.k,
                                        contract=o.signal.month,
                                        side=o.side,
                                        quantity=o.quantity,
                                        risk=o.risk,
                                        cap=o.cap,
                                        reason=o.leg.reason,
                                        net=o.priced.net,
                                        votes="|".join(proposals[p, arm].get(o.signal.i, ()))
                                        if o.signal.k != anchor
                                        else anchor,
                                    )
                                )
                            if p == PP:
                                legs.extend(transactions(label, arm, c, b))
                    for old, new in fronts(p):
                        left, right = key(p, old, overlay), key(p, new, overlay)
                        fixed = None
                        if p == PP and old == "both2":
                            fixed = matched(t, right, y, c, books[old], books[new], new)[0]["matched"]
                        d = changes(books[old], books[new])
                        effects.append(dict(before=left, after=right, cost=c, restart=y, **d, matched=fixed))
                        if y in STARTS and c in BOTH:
                            changesets[left, right, c] = aligned(books[old], books[new])[1]
                pace.pace()
        if amounts:
            for (k, c), v in sample(amounts, NOMINAL, pace).items():
                funds[k].setdefault("bounds" if y == 2021 else "recent_bounds", {})[c] = v
            for (left, right, c), v in sample(changesets, DIFF, pace).items():
                bounds.setdefault(left + "/" + right, {}).setdefault(str(y), {})[c] = v
        print("All-root checks", y, len(metrics), flush=True)
    data = {}
    for k, row in funds.items():
        data[k] = dict(
            gate=evaluate_gate(row),
            later=later(row["late"]),
            nominated=False,
            baseline={str(y): {c: levels(row[period][c]) for c in BOTH} for y, period in PERIOD.items()},
        )
    publish(OUT, dict(books=funds, contrasts=bounds), check)
    publish(PANEL, data, check)
    for path, rows in ((INTENTS, intents), (TABLE, metrics), (FILLS, tickets), (PRICING, legs), (CONTRASTS, effects)):
        publish(path, content(rows), check)
    print("Family views", len(funds), "settled orders", len(tickets))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
