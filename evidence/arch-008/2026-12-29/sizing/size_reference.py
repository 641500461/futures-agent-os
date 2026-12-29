"""Independent discrete-lot enumerator for funding, tariff, margin and re-selection controls.

Uses the same completed signal tape. No imports from the primary sizing, cash or pricing loop.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import accumulate
from fractions import Fraction
import argparse
from size_rules import (
    HERE,
    DAYS,
    FIRST,
    YEARS,
    STARTS,
    BOTH,
    START,
    TIERS,
    GROUPS,
    SPECS,
    HOG,
    CU,
    Signal,
    require,
    read,
    publish,
    build,
    src,
    ss,
)
from focus_sensitivity import charge
from size_challenge import WATCH

FOLLOW = read(HERE / "follow.json")["reselection"]
UNIVERSE = sorted(n for n, (g, m, p) in SPECS.items() if g in FOLLOW["groups"] and p == "pool")
require(len(UNIVERSE) == 48, "TRAINING_SET")
REF = HERE / "funding.json.gz"
WALK = HERE / "selection.json.gz"
STYLES = ("quality", "cadence", "complement")


@dataclass(slots=True)
class Ticket:
    s: Signal
    n: int
    risk: int
    held: int
    stop: int
    margin: int
    pnl: int
    fee: int
    slip: int
    extra: int
    fee_round: int


def choose_quantity(s, book, mode, cash, margin):
    capital = min(START, cash)
    current = sum(a for _, a, b, c in book)
    room = capital // 200 - current
    fund = cash - sum(b for _, a, b, c in book)
    aux = sum(a for _, a, b, c in book if c)
    extra = s.role != "core"
    remainder = capital * 3 // 2000 - aux
    if mode == "dynamic" and remainder < 0:
        return None
    for count in range(5, 0, -1):
        buffer = 2 * (count - 1) * s.tick
        risk = count * s.risk + buffer
        held = count * ((s.reserve * margin + 1) // 2) + buffer
        if risk > room or risk > capital * TIERS[s.p] // 1_000_000 or held > fund:
            continue
        if mode == "dynamic" and extra and risk > remainder:
            continue
        if count > 1:
            if mode == "one" or (mode == "reserve" and 10 * held > capital):
                continue
            if mode == "risk" and risk * 1000 > capital:
                continue
            if mode == "dynamic":
                if extra and risk * 2000 > capital:
                    continue
                if not extra and (risk * 400 > capital or risk * max(1, 3 - len(book)) > room):
                    continue
        return count, risk, held
    return None


def post(x, s, case, qty, net, tariff, margin):
    """Rebuild daily P&L from gross fen, entry/exit dates and one-lot costs."""
    p = s.p
    path = "delay" if case == "combined" else "base"
    e = x.paths[s.key][path]
    if isinstance(e, str):
        require(e in ("empty", "band"), "UNSETTLED")
        return None
    count, risk, held = qty
    i = s.i
    j = i + len(e["marks"]) - 1
    a, b, c, d, first, last, scale = e["costs"][0]
    ticks = 1
    if case != "base":
        a, b, ticks = c, d, 2
    else:
        scale = 1
    if tariff and p in (HOG, CU):
        a = charge(p, DAYS[i], i == j, True, a)
        b = charge(p, DAYS[j], i == j, False, b)
    paid = scale * count
    slip = ticks * count + count - 1
    net[i] -= first * slip + a * paid
    net[j] -= last * slip + b * paid
    total = -((first + last) * slip + (a + b) * paid)
    for day, (v,) in enumerate(e["marks"], i):
        total += v * count
        net[day] += v * count
    # One extra tick for each additional lot. The worst rounded increase in notional fees
    # is bounded separately on both sides, ignoring any actual offset from the sale side.
    rounding = 0
    if p in (CU, HOG) and count > 1:
        fee = ss.costs(p)[0]
        close = fee.today if i == j else fee.old
        rounding = scale * (count - 1) * (fee.fee(first // fee.mult, fee.start) + fee.fee(last // fee.mult, close))
    return Ticket(
        s,
        count,
        risk,
        held,
        j,
        (e["margin"] * margin + 1) // 2 * count,
        total,
        paid * (a + b),
        slip * (first + last),
        (first + last) * count,
        rounding,
    )


def replay(x, picks, case, *, tariff=False, margin=2):
    require(case in ("base", "stress", "combined") and margin in (2, 3, 4), "CONTROL")
    active = []
    orders = []
    net = [0] * len(DAYS)
    cash = START
    peak = joint = slots = over = 0
    for y, name in sorted(picks.items()):
        require(not active or all(t.stop < FIRST[y] for t in active), "YEAR")
        active = []
        if name is None:
            continue
        group, mode, p = SPECS[name]
        agenda = x.agenda(name)
        for i in range(FIRST[y], FIRST.get(y + 1, len(DAYS))):
            if active:
                active = [t for t in active if t.stop >= i]
            if i in agenda:
                commit = [(t.s.p, t.risk, t.held, t.s.role != "core") for t in active]
                for s in agenda[i]:
                    if len(commit) == GROUPS[group]["slots"] or any(m == s.p for m, a, b, c in commit):
                        continue
                    q = choose_quantity(s, commit, mode, cash, margin)
                    if not q:
                        continue
                    n, r, h = q
                    commit.append((s.p, r, h, s.role != "core"))
                    ticket = post(x, s, case, q, net, tariff, margin)
                    if ticket:
                        orders.append(ticket)
                        active.append(ticket)
            if active:
                bound = sum(t.margin for t in active)
                peak = max(peak, bound)
                joint = max(joint, sum(t.risk for t in active))
                slots = max(slots, len(active))
                over += int(min(cash, cash + net[i]) < bound)
            cash += net[i]
    require(sum(t.pnl for t in orders) == sum(net) == cash - START, "SETTLEMENT")
    return net, orders, dict(margin_days=over, peak_margin_bound=peak, peak_risk=joint, peak_slots=slots)


def stats(net, orders, first, last):
    lo = FIRST[first]
    hi = FIRST.get(last + 1, len(DAYS))
    t = [a for a in orders if lo <= a.s.i < hi]
    v = net[lo:hi]
    peak = START
    dd = 0
    for z in accumulate(v, initial=START):
        peak = max(peak, z)
        dd = max(dd, peak - z)
    total = sum(v)
    require(total == sum(a.pnl for a in t), "ISOLATED_CASH")
    by_year = {str(y): sum(net[FIRST[y] : FIRST.get(y + 1, len(DAYS))]) for y in range(first, last + 1)}
    return dict(
        net=total,
        dd=dd,
        trades=len(t),
        lots=sum(a.n for a in t),
        annual=by_year,
        fee=sum(a.fee for a in t),
        slip=sum(a.slip for a in t),
        supplement=sum(a.pnl for a in t if a.s.role != "core"),
        ex3=total - sum(sorted([a.pnl for a in t if a.pnl > 0], reverse=True)[:3]),
        breach=sum(
            -a.pnl > min(START, START + sum(net[lo : a.s.i])) * TIERS[a.s.p] // 1_000_000 for a in t if -a.pnl > a.risk
        ),
        plus_tick=total - sum(a.extra for a in t),
        rounded_floor=total - sum(a.fee_round for a in t),
    )


def history(x, pace, check):
    """Two implementations must match all stress and ordinary calendar deltas exactly."""
    data = read(HERE / "cash.json.gz")
    training = {y: {} for y in FOLLOW["starts"]}
    audit = Counter()
    result = {}
    for year in STARTS:
        obs = data[str(year)]
        bucket = result[str(year)] = {}
        for name in SPECS:
            choices = {y: name for y in YEARS if y >= year}
            for case in BOTH:
                net, tickets, bounds = replay(x, choices, case)
                basic = stats(net, tickets, year, YEARS[-1])
                wanted = obs["scores"][name][case]
                require(net[FIRST[year] :] == obs["daily"][name][case]["net"], "DAILY_REPLICA")
                for k, val in {**basic, **bounds}.items():
                    if k in wanted:
                        require(val == wanted[k], "MATCH_" + name + "_" + str(year) + "_" + case + "_" + k)
                audit.update(ledgers=1, dates=len(net) - FIRST[year], trades=len(tickets))
                if year == 2021 and name in UNIVERSE:
                    for y, files in training.items():
                        files.setdefault(name, {})[case] = stats(net, tickets, year, y - 1)
                if name not in WATCH:
                    continue
                fixed = {**basic, **bounds}
                fixed["twice_vs_floor"] = min(accumulate(net, initial=START)) - 2 * bounds["peak_margin_bound"]
                rows = bucket.setdefault(name, {})[case] = {"base": fixed}
                for code, scale, fee in (("tariff", 2, True), ("x15", 3, False), ("x20", 4, False)):
                    nxt, fills, limits = replay(x, choices, case, margin=scale, tariff=fee)
                    rows[code] = {**stats(nxt, fills, year, YEARS[-1]), **limits}
                if name.endswith((".one", ".dynamic", ".risk")):
                    for code in ("x15", "x20"):
                        if rows[code]["net"] != fixed["net"]:
                            require(
                                rows[code]["trades"] != fixed["trades"] or rows[code]["lots"] != fixed["lots"],
                                "FUNDING",
                            )
            if pace:
                pace.pace()
        print("Independent replay", year, dict(audit), flush=True)
    publish(REF, dict(audit=audit, results=result), check)
    return training


def rank(files, style):
    require(style in STYLES, "STYLE")
    scores = {}
    for name, pair in files.items():
        row = pair["stress"]
        if any(z["net"] <= 0 or z["breach"] for z in pair.values()):
            continue
        if style == "cadence" and not 40 * len(row["annual"]) <= row["trades"] <= 60 * len(row["annual"]):
            continue
        if style == "complement" and not name.startswith("base."):
            base = "base." + name.split(".")[-1]
            if any(z["supplement"] <= 0 or z["net"] <= files[base][case]["net"] for case, z in pair.items()):
                continue
        scores[name] = Fraction(row["ex3"], max(1, row["dd"]))
    return sorted(scores, key=lambda name: (-scores[name], name))


def selection(x, training, check):
    output = {}
    for style in STYLES:
        ranked = {y: rank(entries, style) for y, entries in training.items()}
        picks = {y: members[0] if members else None for y, members in ranked.items()}
        row = output[style] = dict(
            picks={str(y): n for y, n in picks.items()}, ranking={str(y): members for y, members in ranked.items()}
        )
        print(style, picks, flush=True)
        for case in (*BOTH, "combined"):
            net, tickets, bounds = replay(x, picks, case)
            row[case] = dict(
                **stats(net, tickets, 2023, 2026),
                **bounds,
                counts={str(y): sum(FIRST[y] <= t.s.i < FIRST.get(y + 1, len(DAYS)) for t in tickets) for y in picks},
                journal=[[t.s.i, t.s.p, t.s.k, t.n, t.risk, t.held, t.pnl] for t in tickets],
                daily=net[FIRST[2023] :],
            )
    publish(WALK, dict(trained={str(y): d for y, d in training.items()}, result=output), check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    opt = parser.parse_args()
    panel = build()
    selection(panel, history(panel, src.Pacer(), opt.check), opt.check)
