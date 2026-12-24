"""Fund two independent openings. A missed leg is left unhedged, never silently removed."""

from __future__ import annotations
import argparse
from collections import Counter
from itertools import combinations
from medium_source import HERE, DAYS, YEARS, WEEK, CASES, STOPS, START, limit, read, publish, require, variant
from medium_book import price, Result
from medium_data import load
from medium_audit import times

PLAN = read(HERE / "pairs-plan.json")
PAIRS = ("extremes", "cross", "residual", "linked")
LABELS = dict(extremes="多强空弱", cross="两端周线确认", residual="相对同组强弱", linked="关联品种分化")
LINKS = {frozenset(v) for v in PLAN["links"]}
FILE = HERE / "pairs.json.gz"
require(tuple(PLAN["pairs"]) == PAIRS, "PAIR_POLICY")


def combination(group, idea, i):
    require(idea in PAIRS, "PAIR_KEY")

    def score(p):
        a = group[p].stats
        return a["residual"] if idea == "residual" else round(a["z20"] + a["z60"] + a["z120"], 7)

    ready = []
    asynchronous = 0
    for p, q in combinations(group, 2):
        x, y = score(p), score(q)
        if x is None or y is None or x == y:
            continue
        if x < y:
            p, q = q, p
            x, y = y, x
        if idea == "linked":
            if frozenset((p, q)) not in LINKS or round(x - y, 7) < 2:
                continue
        elif idea == "extremes":
            if x <= 0 or y >= 0 or group[p].stats["rank"] != 1 or group[q].stats["rank"] != -1:
                continue
        elif group[p].votes[idea][0] != 1 or group[q].votes[idea][0] != -1:
            continue
        if times(p, i, False)[0] != times(q, i, False)[0]:
            asynchronous += 1
            continue
        ready.append((round(y - x, 7), p, q))
    return sorted(ready), asynchronous


def select(options, group, cash, k, counters):
    for _, p, q in options:
        risk = group[p].checks[k][0] + group[q].checks[k][0]
        margin = group[p].checks[k][1] + group[q].checks[k][1]
        if risk > limit(cash):
            counters["budget"] += 1
            continue
        if margin > cash:
            counters["capital"] += 1
            continue
        return (p, q), risk, margin
    return None


def opportunity(selected, group, case, stop, day, cash):
    names, risk, reserve = selected
    legs = []
    misses = {}
    for d, p in zip((1, -1), names, strict=True):
        side = -d if case == "reverse" else d
        row = group[p]
        key = stop[0] + ("+" if side == 1 else "-") + variant(case, False)
        path = row.paths[key]
        if isinstance(path, str):
            require(path in ("empty", "band"), "NO_MATCH")
            misses[p] = path
            continue
        leg = Result(*path)
        cost = price(p, leg, "base" if case == "quarter" else case)
        legs.append(
            dict(
                p=p,
                s=row.symbol,
                side=side,
                entry=leg.start_minute,
                exit=leg.end_minute,
                end=day + len(leg.marks) - 1,
                reason=leg.reason,
                net=cost.net,
                fee=cost.fee_in + cost.fee_out,
                slip=cost.slip_in + cost.slip_out,
                penalty=cost.penalty,
                gross=sum(leg.marks),
                pnl=cost.pnl,
                margin=leg.margin,
                gap=leg.gap,
            )
        )
    if not legs:
        return None
    end = max(t["end"] for t in legs)
    both = len(legs) == 2
    split = min(t["end"] for t in legs)
    tail = 0
    pnl = [0] * (end - day + 1)
    for t in legs:
        for i, delta in enumerate(t["pnl"]):
            pnl[i] += delta
            if both and i + day > split:
                tail += delta
    net = sum(pnl)
    require(sum(t["net"] for t in legs) == net and (net >= -limit(cash) or any(t["gap"] for t in legs)), "PAIR_CASH")
    require(DAYS[day][:4] == DAYS[end][:4], "PAIR_TIME")
    return dict(
        names=list(names),
        begin=day,
        end=end,
        legs=legs,
        misses=misses,
        risk=risk,
        reserve=reserve,
        before=cash,
        cap=limit(cash),
        tail=tail,
        days_alone=end - split if both else len(pnl),
        net=net,
        pnl=pnl,
        breach=int(-net > limit(cash)),
    )


def simulate(data, idea, stop, case):
    cash = peak = START
    drawdown = calls = 0
    k = STOPS.index(stop)
    busy = -1
    episodes = []
    annual = {str(y): 0 for y in data.years}
    reasons = Counter()
    for i, group in enumerate(data.rows):
        if not WEEK[i]:
            continue
        options, mismatch = combination(group, idea, i)
        reasons["asynchronous_pairs"] += mismatch
        reasons["possible_pairs"] += len(options)
        if i <= busy:
            reasons["occupied"] += 1
            continue
        choice = select(options, group, cash, k, reasons)
        if choice is None:
            continue
        episode = opportunity(choice, group, case, stop, i, cash)
        if not episode:
            reasons["both_missed"] += 1
            continue
        episodes.append(episode)
        busy = episode["end"]
        annual[DAYS[i][:4]] += episode["net"]
        floor = cash
        for delta in episode["pnl"]:
            cash += delta
            floor = min(cash, floor)
            peak = max(peak, cash)
            drawdown = max(drawdown, peak - cash)
        calls += int(floor < sum(t["margin"] for t in episode["legs"]))
    amounts = [e["net"] for e in episodes]
    legs = [t for e in episodes for t in e["legs"]]
    good = sorted((v for v in amounts if v > 0), reverse=True)
    loss = -sum(x for x in amounts if x < 0)
    numbers = Counter()
    for t in legs:
        numbers.update({key: t[key] for key in ("gross", "fee", "slip", "penalty")})
    net = cash - START
    require(
        net
        == sum(amounts)
        == sum(annual.values())
        == numbers["gross"] - numbers["fee"] - numbers["slip"] - numbers["penalty"],
        "PAIRED",
    )
    single = [e["net"] for e in episodes if e["misses"]]
    stats = dict(
        episodes=len(amounts),
        net=net,
        annual=annual,
        dd=drawdown,
        legs=len(legs),
        wins=len(good),
        factor=round(sum(good) / loss, 6) if loss else None,
        ex3=net - sum(good[:3]),
        reasons=dict(reasons),
        breach=sum(e["breach"] for e in episodes),
        margin_call=calls,
        tail=sum(e["tail"] for e in episodes),
        single=len(single),
        single_net=sum(single),
        complete=len(amounts) - len(single),
        long_net=sum(t["net"] for t in legs if t["side"] == 1),
        short_net=sum(t["net"] for t in legs if t["side"] == -1),
        **{k: numbers[k] for k in ("gross", "fee", "slip", "penalty")},
    )
    return dict(stats=stats, episodes=episodes)


def evaluate(data):
    out = {}
    for idea in PAIRS:
        for stop in STOPS:
            variant_data = {}
            for case in CASES:
                v = simulate(data, idea, stop, case)
                if case != "base":
                    v.pop("episodes")
                variant_data[case] = v
            out[idea + "/" + stop] = variant_data
    return out


def paired(check=False):
    d = load()
    require(d.years == YEARS, "PAIR_SCOPE")
    r = evaluate(d)
    publish(FILE, r, check)
    print("two-leg diagnostic", len(r), "books", len(r) * len(CASES), "scenarios")


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    paired(arg.parse_args().check)
