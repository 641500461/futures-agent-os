"""Event-time, one-lot paths over derived intervals. No contract splices or ex-post skipped losses."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import accumulate
from math import sqrt
from typing import NamedTuple

from intervals import CROSS, DELAYS, SIDES, Leg
from signals import propose
from sources import require

SCENARIOS = ("base", "project", "double", "stress")
DELAY = 5


class Step(NamedTuple):
    i: int  # source signal and opening attempt
    j: int  # realized exit or mark
    s: int
    symbol: str
    enter: bool
    exit: bool
    leg: Leg


@dataclass
class Trace:
    product: str
    horizon: str
    dates: tuple
    signals: tuple
    delay: int
    steps: list = field(default_factory=list)
    issues: Counter = field(default_factory=Counter)
    invalid: str | None = None


def directions(candidate, snapshots, dates, kind="normal"):
    require(kind in ("normal", "opposite", "long", "short"), "CONTROL")
    values = []
    for d in dates:
        snap = snapshots[d]
        if kind in ("long", "short"):
            signal = int(bool(snap.higher) and candidate.key in snap.bars) * (1 if kind == "long" else -1)
        else:
            signal = propose(candidate, snap)
            if kind == "opposite":
                signal = -signal
        values.append(signal)
    return tuple(values)


def replay(product, horizon, panel, signals, delay=3):
    """A continued SW interval is marked and its stop is reanchored. No spurious close/open fee."""
    dates = tuple(panel)
    cross = horizon in CROSS
    require(dates == tuple(sorted(set(dates))) and len(dates) == len(signals), "UNSORTED")
    require(delay in DELAYS and set(signals) <= {0, -1, 1}, "PROPOSALS")
    trace = Trace(product, horizon, dates, signals, delay)
    limit = len(dates) - int(cross)
    active = None
    for i in range(limit):
        d = dates[i]
        row = panel[d]
        symbol = row["contract"]
        s = signals[i]
        require(not active or active == (s, symbol), "OVERNIGHT_STATE")
        if not s:
            continue
        j = i + int(cross)
        other = panel[dates[j]]
        if cross:
            interval = other["from_prior"]
            if not interval or interval["contract"] != symbol or interval["days_hash"] != row["days_hash"]:
                trace.invalid = f"{d}/broken_link"
                break
        else:
            interval = row["moves"]
        outcome = interval[horizon][DELAYS.index(delay) * 2 + SIDES.index(s)]
        if isinstance(outcome, str):
            trace.issues[outcome] += 1
            if not active and outcome in ("unfilled", "budget"):
                continue
            trace.invalid = f"{d}/{outcome}"
            break
        leg = Leg(*outcome)
        require(leg.worst <= min(leg.gross, 0), "ADVERSE_MARK")
        # At the next rebalance, only the policy known from the completed 14:45 snapshot
        # and the previous trading date's main-contract assignment can retain a position.
        keep = (
            horizon == "SW"
            and j < limit
            and not leg.stopped
            and not leg.exit_lag
            and signals[j] == s
            and other["contract"] == symbol
        )
        step = Step(i, i if leg.early else j, s, symbol, not active, not keep, leg)
        trace.steps.append(step)
        if row["day"] != [75, 60, 90] or (j != i and not leg.early and other["day"] != [75, 60, 90]):
            trace.issues["partial_source"] += 1
        if leg.thin:
            trace.issues["thin"] += 1
        if leg.exit_lag:
            trace.issues["late_exit"] += 1
        if horizon == "SW" and j < limit and other["contract"] != symbol and not leg.stopped:
            trace.issues["roll_exit"] += 1
        active = (s, symbol) if keep else None
    require(trace.invalid is not None or active is None, "OPEN_AT_END")
    return trace


def components(product, t, scenario):
    """Compute entry/exit commissions and slippage in fen from the two actual transaction prices."""
    lgr = t.leg
    double = scenario in ("double", "stress")
    k = 2 if double else 1
    fee_mult = (4 if product == "DCE.i" else 2) if scenario == "stress" else 1
    charge_in = lgr.heavy_in if double else lgr.charge_in
    ct = lgr.heavy_out if double else lgr.charge_out
    cy = lgr.old_heavy if double else lgr.old_out
    closing = cy if not t.enter else ct
    if scenario != "project":
        closing = max(closing, cy)
    inside = (charge_in - k * lgr.slip_in) * fee_mult if t.enter else 0
    outside = (closing - k * lgr.slip_out) * fee_mult if t.exit else 0
    si = k * lgr.slip_in if t.enter else 0
    so = k * lgr.slip_out if t.exit else 0
    require(min(inside, outside, si, so) >= 0, "NEGATIVE_FEE")
    return inside, outside, si, so


def drawdown(pnl):
    peak = worst = 0
    for value in accumulate(pnl):
        peak = max(peak, value)
        worst = max(worst, peak - value)
    return worst


def period(d, m):
    if m == 12:
        return d[:4]
    n = (int(d[5:7]) - 1) // m + 1
    return d[:4] + {1: "M", 3: "Q", 6: "H"}[m] + str(n).zfill(2 if m == 1 else 1)


def by_period(dates, values, m):
    groups = defaultdict(int)
    for d, v in zip(dates, values, strict=True):
        groups[period(d, m)] += v
    return dict(groups)


def tstat(series):
    """Only a training ranking feature. Statistical screening uses dependent resampling."""
    n = len(series)
    if n < 2:
        return 0.0
    total = sum(series)
    v = sum(x * x for x in series) - total * total / n
    return round(total / sqrt(n * v / (n - 1)), 5) if v > 0 else 0.0


class Ledger(NamedTuple):
    metrics: dict
    daily: list
    deals: list


def ledger(trace, scenario="base"):
    require(scenario in SCENARIOS, "SCENARIO")
    dates = trace.dates
    daily = [0] * len(dates)
    deals = []
    fees = slip = gross = 0
    period_risk = 0
    active = None
    for t in trace.steps:
        fill = t.leg
        fi, fo, si, so = components(trace.product, t, scenario)
        if t.enter:
            require(active is None, "OVERLAP")
            active = dict(
                start=dates[t.i],
                symbol=t.symbol,
                side=t.s,
                gross=0,
                fees=0,
                slip=0,
                worst=0,
                thin=False,
                budget=fill.budget,
                length=0,
            )
        require(active is not None and active["symbol"] == t.symbol and active["side"] == t.s, "MISSING_POSITION")
        period_risk = max(period_risk, -fill.worst + fi + fo + si + so)
        active["worst"] = min(
            active["worst"], active["gross"] - active["fees"] - active["slip"] + fill.worst - fi - fo - si - so
        )
        daily[t.i] -= fi + si
        daily[t.j] += fill.gross - fo - so
        fees += fi + fo
        slip += si + so
        gross += fill.gross
        active["gross"] += fill.gross
        active["fees"] += fi + fo
        active["slip"] += si + so
        active["thin"] |= bool(fill.thin)
        active["length"] += 1
        if t.exit:
            active.update(
                end=dates[t.j],
                net=active["gross"] - active["fees"] - active["slip"],
                stopped=fill.stopped,
                gap=fill.gap,
            )
            deals.append(active)
            active = None
    require(trace.invalid or active is None, "UNCLOSED")
    require(sum(daily) == gross - fees - slip, "INCONSISTENT_CASH")
    profits = [a["net"] for a in deals]
    require(trace.invalid or sum(profits) == sum(daily), "TRADE_RECONCILIATION")
    trimmed = sum(daily) - sum(sorted([v for v in daily if v > 0], reverse=True)[:3])
    years = by_period(dates, daily, 12)
    half = by_period(dates, daily, 6)
    quarter = by_period(dates, daily, 3)
    metric = dict(
        valid=not trace.invalid,
        invalid=trace.invalid,
        days=len(dates),
        signals=sum(1 for s in trace.signals if s),
        issues=dict(trace.issues),
        trades=len(deals),
        intervals=len(trace.steps),
        gross=gross,
        fees=fees,
        slip=slip,
        net=None if trace.invalid else sum(daily),
        closed_net=sum(profits),
        drawdown=drawdown(daily),
        worst_interval=period_risk,
        win=sum(v > 0 for v in profits),
        positive=sum(max(v, 0) for v in profits),
        negative=sum(min(v, 0) for v in profits),
        best=max(profits, default=0),
        worst=min(profits, default=0),
        worst_intratrade=min((a["worst"] for a in deals), default=0),
        stops=sum(a["stopped"] for a in deals),
        gaps=sum(a["gap"] for a in deals),
        long=sum(a["side"] == 1 for a in deals),
        long_net=sum(a["net"] for a in deals if a["side"] == 1),
        short_net=sum(a["net"] for a in deals if a["side"] == -1),
        thin_adjusted=sum(min(a["net"], 0) if a["thin"] else a["net"] for a in deals),
        trimmed=trimmed,
        annual=years,
        half=half,
        quarter=quarter,
        half_trades=by_period(dates, starts_by_day(dates, deals), 6),
        score=tstat(daily),
    )
    return Ledger(metric, daily, deals)


def starts_by_day(dates, deals):
    counts = Counter(a["start"] for a in deals)
    return [counts[d] for d in dates]


def trials(p, rule, panel, snaps, controls=False):
    signals = directions(rule, snaps, tuple(panel))
    available = directions(rule, snaps, tuple(panel), "long") if controls else None
    return simulate(p, rule, panel, signals, available)


def simulate(p, rule, panel, signals, available=None):
    main = replay(p, rule.horizon, panel, signals)
    late = replay(p, rule.horizon, panel, signals, DELAY)
    traces = {"base": main, "later": late}
    ledgers = {name: ledger(main, name) for name in SCENARIOS}
    ledgers["later"] = ledger(late)
    ledgers["combined"] = ledger(late, "stress")
    if available is not None:
        for how, counter in (
            ("long", available),
            ("short", tuple(-s for s in available)),
            ("opposite", tuple(-s for s in signals)),
        ):
            traces[how] = replay(p, rule.horizon, panel, counter)
            ledgers[how] = ledger(traces[how])
    return traces, ledgers
