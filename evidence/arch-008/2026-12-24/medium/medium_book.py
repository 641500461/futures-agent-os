"""Sequential one-position books with one ex ante choice before any fill path access."""

from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
from medium_source import (
    PRODUCTS,
    START,
    YEARS,
    DAYS,
    LAST,
    WEEK,
    STOPS,
    CASES,
    IDEAS,
    limit,
    month,
    require,
    variant,
    start,
)
from swing_book import Account, Fill, price, summary
from swing_paths import Result


@dataclass(frozen=True, slots=True)
class Policy:
    product: str
    idea: str
    stop: str
    daily: bool = False
    quick: bool = False
    funded: bool = True

    @property
    def name(self):
        return "/".join((self.product, self.idea, self.stop))


@dataclass(slots=True)
class Outcome:
    account: Account
    metric: dict
    details: list
    flow: Counter


def proposals(group, chosen):
    found = []
    size = 0
    p = chosen.product
    for market in PRODUCTS if p == "all" else (p,):
        if market not in group:
            continue
        size += 1
        row = group[market]
        code = chosen.idea
        if code in ("long", "short"):
            sign, fast = (1 if code == "long" else -1), False
        else:
            sign, fast = row.votes[code]
        if sign:
            found.append((-abs(row.stats["z60"]), market, sign, fast or chosen.quick))
    return size, sorted(found)


def select(group, candidates, policy, equity, stages):
    stop = STOPS.index(policy.stop)
    for ix, (_, p, side, fast) in enumerate(candidates):
        risk, reserve = group[p].checks[stop]
        require(risk > 0 and reserve > 0, "INPUT_RISK")
        if policy.funded and risk > limit(equity):
            stages["budget"] += 1
            continue
        if reserve > equity:
            stages["capital"] += 1
            continue
        stages["conflicts"] += len(candidates) - ix - 1
        return p, side, fast, risk, reserve
    return None


def run(data, policy, case, choices=None):
    """Choices are pre-frozen by calendar year. Each book has its own cash, busy dates and costs."""
    p = policy.product
    require(p in (*PRODUCTS, "all") and case in CASES and policy.stop in STOPS, "BOOK")
    require(not policy.daily or case in ("base", "stress", "double", "reverse", "thin"), "DAILY_CLOCK")
    begin = LAST[2022] + 1 if choices is not None else start(p)
    end = data.end
    require(len(data.rows) == end + 1 and begin <= end, "FRAME_DATES")
    dates = DAYS[begin : end + 1]
    ledger = Account(p, "budget" if policy.funded else "one", case, dates, [0] * len(dates))
    stop_at = -1
    flow = Counter()
    details = []
    for i in range(begin, end + 1):
        if not policy.daily and not WEEK[i]:
            continue
        active = policy if choices is None else choices[int(DAYS[i][:4])]
        if not active:
            flow["cash"] += 1
            continue
        require(active.product == p and active.daily == policy.daily and active.funded == policy.funded, "CHOICE_SCOPE")
        group = data.rows[i]
        ready, picks = proposals(group, active)
        flow.update(decisions=1, available=ready, signals=len(picks), idle=ready - len(picks))
        if i <= stop_at:
            flow.update(occupied=1, held=len(picks))
            continue
        selected = select(group, picks, active, ledger.cash, flow)
        if not selected:
            continue
        product, side, fast, risk, reserve = selected
        chosen = group[product]
        if case == "reverse":
            side = -side
        key = active.stop[0] + ("+" if side > 0 else "-") + variant(case, fast)
        path = chosen.paths[key]
        if isinstance(path, str):
            require(path in ("band", "empty"), "UNAVAILABLE")
            flow[path] += 1
            continue
        leg = Result(*path)
        priced = price(product, leg, case if case != "quarter" else "base")
        cap = limit(ledger.cash)
        stop_at = i + len(priced.pnl) - 1
        require(
            stop_at <= end and DAYS[i][:4] == DAYS[stop_at][:4] and leg.start_minute <= leg.end_minute, "EXIT_DATES"
        )
        require(
            chosen.symbol == month(product, i) and all(month(product, j) == chosen.symbol for j in range(i, stop_at)),
            "HELD_ROLL",
        )
        require(not active.funded or (risk <= cap and (priced.net >= -cap or leg.gap)), "LOSS_ACCOUNTING")
        fill = Fill(
            active.idea, side, chosen.symbol, i - begin, stop_at - begin, ledger.cash, cap, risk, reserve, leg, priced
        )
        ledger.orders.append(fill)
        ledger.net[i - begin : stop_at - begin + 1] = priced.pnl
        ledger.cash += priced.net
        flow["trades"] += 1
        details.append((product, active.stop, fast, chosen.state, key))
    require(
        flow["signals"] == sum(flow[k] for k in ("held", "budget", "capital", "conflicts", "band", "empty", "trades")),
        "OPPORTUNITIES",
    )
    require(ledger.cash == START + sum(ledger.net) and len(ledger.orders) == len(details) == flow["trades"], "EQUITY")
    ledger.stages = flow
    return Outcome(ledger, summary(ledger), details, flow)


def eligible_choice(base, stress, delay):
    floor = min(base["ex3"], stress["net"], delay["net"])
    ok = (
        base["trades"] >= 10
        and min(base["counts"].values()) >= 1
        and sum(x > 0 for x in base["annual"].values()) >= 2
        and floor > 0
        and all(x["breach"] == x["margin_call"] == x["over_cap"] == 0 for x in (base, stress, delay))
    )
    return floor if ok else None


def select_year(data, year):
    require(year in YEARS[2:] and data.years[-1] == year - 1 and data.end == LAST[year - 1], "SELECTION_CUTOFF")
    out = {}
    for p in PRODUCTS:
        scores = {}
        ranked = []
        for stop in STOPS:
            for idea in IDEAS:
                policy = Policy(p, idea, stop)
                a, b, c = [run(data, policy, k).metric for k in ("base", "stress", "delay")]
                require(a["last"] == DAYS[LAST[year - 1]], "HORIZON")
                score = eligible_choice(a, b, c)
                scores[idea + "/" + stop] = dict(
                    net=a["net"],
                    stress=b["net"],
                    delay=c["net"],
                    trades=a["trades"],
                    ex3=a["ex3"],
                    positive_years=sum(v > 0 for v in a["annual"].values()),
                    min_count=min(a["counts"].values()),
                    breaches=[x["breach"] for x in (a, b, c)],
                    score=score,
                )
                if score is not None:
                    ranked.append((-score, idea, stop))
        ranked.sort()
        out[p] = dict(tests=scores, selection=list(ranked[0][1:]) if ranked else None)
    return dict(year=year, through=DAYS[data.end], products=out)
