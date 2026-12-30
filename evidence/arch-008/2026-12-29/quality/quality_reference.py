"""Independent whole-lot enumeration and ledger, forward year selection, fee and funding checks."""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import accumulate
from fractions import Fraction

from quality_rules import (
    HERE,
    DAYS,
    YEARS,
    FIRST,
    STARTS,
    BOTH,
    START,
    TIERS,
    SPECS,
    REGISTRY,
    POLICIES,
    PP,
    CF,
    Y,
    FOCUS,
    UNIVERSE,
    REFERENCE,
    PRIMARY,
    MODES,
    build,
    read,
    publish,
    src,
    require,
)
from size_reference import post, stats as summarize

REF = HERE / "funding.json.gz"
WALK = HERE / "selection.json.gz"


def allowed(g, candidate, previous):
    if not previous or g["secondary"] == "all":
        return True
    head = previous[0][0]
    other = candidate.side == -head.side
    light = candidate.p in {PP, CF, Y}
    return {
        "no": False,
        "solo": False,
        "release": head.p == PP and candidate.p != PP,
        "incoming": candidate.p == PP and head.p != PP,
        "shared": (candidate.p == PP) != (head.p == PP),
        "opposite": other,
        "prior": other and candidate.i > head.i,
        "ppOnly": candidate.p == PP,
        "lightOnly": light,
        "counter": light and other,
        "spare": True,
    }[g["secondary"]]


def quantity(x, s, book, g, mode, cash, high, settled, margin):
    """Independent descending search. Do not use the closed-form floors from the principal book."""
    if len(book) >= g["slots"] or any(q.p == s.p for q, _, _ in book) or not allowed(g, s, book):
        return None
    capital = max(0, min(START, cash))
    risk = sum(r for q, r, a in book)
    reserve = sum(a for q, r, a in book)
    term = x.terms[s.key]
    ppm, maximum, condition = MODES[mode]
    for n in range(5, 0, -1):
        marginal = 2 * (n - 1) * s.tick
        r = n * s.risk + marginal
        h = n * ((s.reserve * margin + 1) // 2) + marginal
        if 200 * (risk + r) > capital or r * 1_000_000 > TIERS[s.p] * capital or reserve + h > cash:
            continue
        if (
            book
            and g["secondary"] in ("spare", "opposite", "prior", "ppOnly", "lightOnly", "counter")
            and 2000 * r > 3 * capital
        ):
            continue
        if n > 1:
            if (
                s.p not in g["add"]
                or maximum < n
                or 10 * h > capital
                or (r + marginal) * 1_000_000 > capital * min(ppm, TIERS[s.p])
            ):
                continue
            if condition == "friction" and (term.friction > s.risk // 10 or term.distance < term.gap):
                continue
            if condition == "trend" and (term.direction != term.week or term.direction != term.move20):
                continue
            if condition == "drawdown" and (high - cash) * 1_000_000 >= 5000 * capital:
                continue
            need = r - s.risk
            if condition == "earned" and sum(settled.values()) < need + sum(v - a.risk for a, v, _ in book):
                continue
            if condition == "local" and settled[s.p] < need:
                continue
        return n, r, h
    return None


def replay(x, picks, case, *, tariff=False, margin=2):
    require(case in (*BOTH, "combined") and margin in (2, 3, 4), "FEE")
    orders = []
    net = [0] * len(DAYS)
    cash = high = START
    peak = joint = slots = over = 0
    settled = Counter()
    active = []
    require(sorted(picks) == list(range(min(picks), max(picks) + 1)), "YEARS")
    for y, name in sorted(picks.items()):
        require(not active or all(t.stop < FIRST[y] for t in active), "YEAR_ISOLATION")
        g, mode, p = REGISTRY[name]
        settings = POLICIES[g]
        key = settings["scope"] if p == "pool" else p + ".base.one"
        agenda = x.agenda(key, exclude=PP if g == "solo" else None)
        for i in range(FIRST[y], FIRST.get(y + 1, len(DAYS))):
            if active:
                for t in active:
                    if t.stop < i:
                        settled[t.s.p] += t.pnl
                active = [t for t in active if t.stop >= i]
            if i in agenda:
                commit = [(t.s, t.risk, t.held) for t in active]
                for s in agenda[i]:
                    q = quantity(x, s, commit, settings, mode, cash, high, settled, margin)
                    if not q:
                        continue
                    commit.append((s, q[1], q[2]))
                    t = post(x, s, case, q, net, tariff, margin)
                    if t:
                        orders.append(t)
                        active.append(t)
            if active:
                bound = sum(t.margin for t in active)
                peak = max(peak, bound)
                joint = max(joint, sum(t.risk for t in active))
                slots = max(slots, len(active))
                over += int(min(cash, cash + net[i]) < bound)
            cash += net[i]
            high = max(high, cash)
    require(sum(t.pnl for t in orders) == sum(net) == cash - START, "REPLICA")
    return net, orders, dict(margin_days=over, peak_margin_bound=peak, peak_risk=joint, peak_slots=slots)


def stats(net, orders, first, last):
    m = summarize(net, orders, first, last)
    lo = FIRST[first]
    hi = FIRST.get(last + 1, len(DAYS))
    pos = sum(max(0, a.pnl) for a in orders if lo <= a.s.i < hi)
    neg = pos - m["net"]
    ratio = Fraction()
    peak = START
    for z in accumulate(net[lo:hi], initial=START):
        peak = max(peak, z)
        if (peak - z) * ratio.denominator > ratio.numerator * peak:
            ratio = Fraction(peak - z, peak)
    m.update(positive=pos, negative=neg, pf_exact=[pos, neg], drawdown_fraction=[ratio.numerator, ratio.denominator])
    return m


def history(x, pace, check):
    data = read(HERE / "cash.json.gz")
    training = {year: {} for year in range(2023, 2027)}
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
                if name not in FOCUS:
                    continue
                fixed = {**basic, **bounds}
                fixed["twice_vs_floor"] = min(accumulate(net, initial=START)) - 2 * bounds["peak_margin_bound"]
                rows = bucket.setdefault(name, {})[case] = {"base": fixed}
                for code, scale, fee in (("tariff", 2, True), ("x15", 3, False), ("x20", 4, False)):
                    nxt, fills, limits = replay(x, choices, case, margin=scale, tariff=fee)
                    rows[code] = {**stats(nxt, fills, year, YEARS[-1]), **limits}
            if pace:
                pace.pace()
        print("Independent replay", year, dict(audit), flush=True)
    publish(REF, dict(audit=audit, results=result), check)
    return training


def better(b, a):
    p, q = b["pf_exact"]
    u, v = a["pf_exact"]
    return (
        b["net"] > a["net"]
        and b["dd"] <= a["dd"]
        and Fraction(*b["drawdown_fraction"]) <= Fraction(*a["drawdown_fraction"])
        and p * v >= u * q
    )


def rank(files):
    eligible = [n for n, v in files.items() if all(better(v[c], files[REFERENCE][c]) for c in BOTH)]
    return sorted(eligible, key=lambda n: (-files[n]["stress"]["net"], n))


def selection(x, training, check):
    ranking = {y: rank(files) for y, files in training.items()}
    picks = {y: names[0] if names else REFERENCE for y, names in ranking.items()}
    output = {"training": {str(y): v for y, v in training.items()}, "ranking": {str(y): v for y, v in ranking.items()}}
    print("Training years only", picks, flush=True)
    for key in ("walk", REFERENCE, PRIMARY):
        choices = picks if key == "walk" else {y: key for y in picks}
        row = output[key] = {"picks": {str(y): n for y, n in choices.items()}}
        for c in (*BOTH, "combined"):
            net, tickets, bounds = replay(x, choices, c)
            fixed = stats(net, tickets, 2023, 2026)
            annual = {}
            for year in picks:
                sub = [t for t in tickets if FIRST[year] <= t.s.i < FIRST.get(year + 1, len(DAYS))]
                annual[str(year)] = dict(trades=len(sub), lots=sum(t.n for t in sub), net=sum(t.pnl for t in sub))
                require(fixed["annual"][str(year)] == annual[str(year)]["net"], "TEST_YEAR")
            row[c] = {**fixed, **bounds, "by_year": annual}
    publish(WALK, output, check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    panel = build()
    selection(panel, history(panel, src.Pacer(), args.check), args.check)
