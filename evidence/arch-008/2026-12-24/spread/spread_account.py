"""One chronological, no-overlap research account. No orders or account services."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from types import SimpleNamespace

from spread_source import DAYS, PRODUCTS, TIERS, START, YEARS, budget, require
from spread_signals import CASES, KEYS
from cashbook import Account, Record, price

TRAIN_CASES = ("base", "stress", "delay")
WALK = "walk"


def identity(key, tier):
    return key + "-" + str(tier)


def scenario(case):
    require(case in CASES, "SCENARIO")
    return {"combined": "delay", "legging": "base", "stress": "base", "thin": "base", "double": "base"}.get(case, case)


def reprice(leg, case):
    if case != "legging" or len(leg.costs) == 1:
        return price(leg, case)
    left, right, op, cl = leg.impact
    a, b = leg.costs
    require(min(left, right, op, cl) >= 0, "REPRICE")
    prices = SimpleNamespace(marks=leg.marks, costs=[a, [op, cl, b[2], b[3], b[4] + left, b[5] + right, b[6]]])
    return price(prices, "base")


@dataclass(frozen=True)
class Panel:
    days: tuple
    tables: dict


def calendar(archive, p):
    require(p in PRODUCTS and tuple(row["day"] for row in archive) == DAYS, "EXCHANGE_DATES")
    rows = []
    for r in archive:
        rec = r["markets"].get(p, {})
        rows.append((rec.get("signals", {}), rec.get("ready", "")))
    return Panel(
        DAYS, {key: tuple(m.get(key, False) if key[0] in ready else None for m, ready in rows) for key in KEYS}
    )


def operate(panel, case, key=None, tier=None, *, policy=None, through=None, journal=None):
    """Test the order envelope before path access. An unpriceable funded path freezes the series."""
    offset = 0
    days = panel.days
    if policy is not None:
        require(key is None and tier is None and set(policy) == set(YEARS[2:]), "PREVIOUS_YEARS")
        offset = next(i for i, d in enumerate(days) if int(d[:4]) == YEARS[2])
    end = len(days) if through is None else sum(int(d[:4]) <= through for d in days)
    require(end > offset, "ACCOUNT_RANGE")
    times = days[offset:end]
    account = Account(times, [0] * len(times))
    counts = account.stages
    code = scenario(case)
    busy = -1
    held_signals = signals = 0
    for i, d in enumerate(times):
        if account.incomplete:
            counts["halted"] += 1
            continue
        if policy is not None:
            tag = policy[int(d[:4])]
            if tag is None:
                require(i > busy, "HELD_INTO_CASH")
                counts["cash"] += 1
                continue
            key, tier = tag
        event = panel.tables[key][i + offset]
        signals += int(bool(event))
        if i <= busy:
            counts["occupied"] += 1
            held_signals += int(bool(event))
            if event and journal is not None:
                journal.append((d, key, "held", None, None))
            continue
        if not event:
            counts["unavailable" if event is None else "idle"] += 1
            continue
        cap = budget(tier, account.cash)
        risk, reserve = event["risk"], event["reserve"]
        if risk > cap:
            status = "budget"
        elif reserve > account.cash:
            status = "capital"
        else:
            value = event["paths"][code]
            if isinstance(value, str):
                require(value in ("band", "empty", "unresolved"), "PATH_CONSTRAINT")
                status = value
                account.incomplete = value == "unresolved"
            else:
                leg = SimpleNamespace(**value)
                require(leg.reason in ("roll", "cut", "time", "spread", "stop") and leg.start <= leg.end, "OPEN")
                px = reprice(leg, case)
                busy = i + len(px.pnl) - 1
                require(
                    i <= busy < len(times) and times[busy] == leg.through and leg.through[:4] == d[:4], "FUTURE_WINDOW"
                )
                require(not account.orders or account.orders[-1].leg.end < leg.start, "REUSED_SLOT")
                require(len(leg.costs) == len(event["months"]) == len(event["products"]) in (1, 2), "LEG_COUNT")
                side = event["side"] * (-1 if case == "reverse" else 1)
                record = Record(
                    key,
                    side,
                    tuple(event["products"]),
                    tuple(event["months"]),
                    i,
                    busy,
                    account.cash,
                    cap,
                    risk,
                    reserve,
                    leg,
                    px,
                    None,
                )
                account.orders.append(record)
                account.net[i : busy + 1] = px.pnl
                account.cash += px.net
                status = "trades"
        counts[status] += 1
        if journal is not None:
            journal.append((d, key, status, cap, risk))
    require(sum(counts.values()) == len(times) and account.cash == START + sum(account.net), "CASH_ACCOUNT")
    require(
        signals
        == held_signals + sum(counts[k] for k in ("budget", "capital", "band", "empty", "unresolved", "trades")),
        "SIGNALS",
    )
    account.signals = signals
    account.held_signals = held_signals
    return account


def metrics(account):
    result = account.metric.copy()
    result.update(signals=account.signals, held=account.held_signals)
    result.update(
        intraday_over=sum(-t.leg.worst + t.priced.fee_in + t.priced.slip_in > t.cap for t in account.orders),
        stress_margin=sum(
            t.before + t.leg.worst - t.priced.fee_in - t.priced.slip_in < t.leg.margin for t in account.orders
        ),
    )
    return result


def investable(measures):
    return all(not a[k] for a in measures for k in ("breach", "over_cap", "margin_call", "incomplete"))


def selection(training):
    """Only a dictionary of already finalized training metrics may enter this comparison."""
    ranking = []
    for (key, tier), cases in training.items():
        require(set(cases) == set(TRAIN_CASES), "LEARNING_CASES")
        ms = list(cases.values())
        if cases["base"]["trades"] < 10 or not investable(ms):
            continue
        numerator = min(a["ex1"] for a in ms)
        if numerator <= 0:
            continue
        denominator = max(100000, max(a["dd"] for a in ms))
        ranking.append((-Fraction(numerator, denominator), tier, key))
    if not ranking:
        return None, None, 0
    score, tier, key = min(ranking)
    return (key, tier), round(-float(score), 8), len(ranking)


def walk_plan(panel, pace=None):
    choices = {}
    diagnostics = {}
    for year in YEARS[2:]:
        info = {}
        for key in KEYS:
            for tier in TIERS:
                priors = {c: operate(panel, c, key, tier, through=year - 1).metric for c in TRAIN_CASES}
                require(all(a["last"][:4] == str(year - 1) for a in priors.values()), "OUT_OF_TIME")
                info[key, tier] = priors
            if pace:
                pace.pace()
        chosen, score, count = selection(info)
        choices[year] = chosen
        diagnostics[str(year)] = dict(
            pick=identity(*chosen) if chosen else None,
            score=score,
            eligible=count,
            training_end=info[KEYS[0], TIERS[0]]["base"]["last"],
        )
    return choices, diagnostics


def matched(low, high):
    require(low.days == high.days, "EQUAL_DATES")

    def index(book):
        return {(t.key, t.begin): t.priced.net for t in book.orders}

    a, b = index(low), index(high)
    shared = b.keys() & a.keys()
    only_higher = b.keys() - a.keys()
    only_lower = a.keys() - b.keys()
    require(all(a[k] == b[k] for k in shared), "MATCHED_PATH")
    added = sum(b[k] for k in only_higher)
    displaced = sum(a[k] for k in only_lower)
    by_year = Counter()
    for candidates, values, side in ((only_higher, b, 1), (only_lower, a, -1)):
        for k in candidates:
            by_year[low.days[k[1]][:4]] += side * values[k]
    require(added - displaced == high.cash - low.cash == sum(by_year.values()), "INCREMENT")
    return dict(
        kept=len(shared),
        added=len(only_higher),
        displaced=len(only_lower),
        added_net=added,
        displaced_net=displaced,
        delta=added - displaced,
        breach=high.metric["breach"] - low.metric["breach"],
        dd=high.metric["dd"] - low.metric["dd"],
        annual=dict(by_year),
    )


def ledger(book):
    """Deduplicate trade details by rule and signal date when rendering. No absolute market prices."""
    return [
        [
            t.key,
            t.begin,
            t.end,
            t.before,
            t.cap,
            t.priced.net,
            t.priced.fee_in + t.priced.fee_out,
            t.priced.slip_in + t.priced.slip_out,
        ]
        for t in book.orders
    ]
