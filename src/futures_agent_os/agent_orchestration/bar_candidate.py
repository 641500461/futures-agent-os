"""Deterministic multi-timeframe proposals. Takes final bars, never subscribes or trades."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_CEILING
from typing import Any, Mapping, NamedTuple, Sequence

from .lh_deterministic_entry import _decimal, _fee

VERSION = "arch008-multiframe-bars/1"
PULLBACK = "PULLBACK_RESUME"
BREAKOUT = "RANGE_BREAKOUT"
ARMS = (PULLBACK, BREAKOUT)
MINUTES = 30
TTL = timedelta(minutes=5)
HORIZON = timedelta(minutes=15)


class Candle(NamedTuple):
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    @classmethod
    def parse(cls, row: Mapping[str, Any]) -> Candle:
        return cls(*(_decimal(row[key]) for key in cls._fields))

    def valid(self, tick: Decimal) -> bool:
        return (
            all(x.is_finite() for x in self)
            and self.volume >= 0
            and self.volume == self.volume.to_integral_value()
            and 0 < self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high
            and all(x % tick == 0 for x in self[:4])
        )

    @property
    def vote(self) -> int:
        return int(self.close > self.open) - int(self.close < self.open)


def combine(bars: Sequence[Candle]) -> Candle:
    return Candle(
        bars[0].open,
        max(b.high for b in bars),
        min(b.low for b in bars),
        bars[-1].close,
        sum((b.volume for b in bars), Decimal(0)),
    )


@dataclass(frozen=True)
class Background:
    day: Candle
    week: Candle
    previous_date: date
    week_start: date
    week_end: date
    trading_days: int


def background(today: date, prior: Sequence[tuple[date, Candle]], tick: Decimal) -> Background:
    """The caller certifies adjacent exchange days, including the successor today."""
    if not prior or prior[-1][0] >= today or any(a[0] >= b[0] for a, b in zip(prior, prior[1:])):
        raise ValueError("INVALID_DAILY_SEQUENCE")
    monday = today - timedelta(days=today.weekday())
    completed = [(d, bar) for d, bar in prior if d < monday]
    if not completed:
        raise ValueError("MISSING_COMPLETED_WEEK")
    last = completed[-1][0]
    first = last - timedelta(days=last.weekday())
    # A preceding trading day outside the selected week witnesses the left edge.
    if prior[0][0] >= first:
        raise ValueError("INCOMPLETE_WEEK")
    week = [(d, bar) for d, bar in completed if d >= first]
    day, previous = prior[-1]
    if not all(bar.valid(tick) for _, bar in prior):
        raise ValueError("INVALID_DAILY_CANDLE")
    rolled = combine([bar for _, bar in week])
    if min(rolled.volume, previous.volume) <= 0:
        raise ValueError("NO_HIGHER_TIMEFRAME_VOLUME")
    return Background(previous, rolled, day, week[0][0], last, len(week))


@dataclass(frozen=True)
class Economics:
    tick: Decimal
    multiplier: Decimal
    opening: Mapping[str, Any]
    closing: Mapping[str, Any]

    @classmethod
    def from_parameters(cls, parameters: Mapping[str, Any]) -> Economics:
        tick = _decimal(parameters["tick_size"])
        mult = _decimal(parameters["multiplier"])
        if min(tick, mult) <= 0:
            raise ValueError("INVALID_TICK_OR_MULTIPLIER")
        fees = parameters["fees"]
        for side in ("open", "close_today"):
            _fee(fees[side], tick, mult)
        return cls(tick, mult, dict(fees["open"]), dict(fees["close_today"]))

    def net(self, sign: int, entry: Decimal, exit_price: Decimal, stress: int = 1) -> Decimal:
        start = entry + sign * self.tick * stress
        end = exit_price - sign * self.tick * stress
        return (
            sign * (end - start) * self.multiplier
            - _fee(self.opening, start, self.multiplier)
            - _fee(self.closing, end, self.multiplier)
        )


def blocked(reason: str, at: str | None, arm: str | None = None) -> dict[str, Any]:
    return dict(
        version=VERSION,
        strategy=arm,
        snapshot_at=at,
        execution_authority=False,
        input_failure=reason,
        candidate=None,
        evaluations=[dict(direction=d, status="BLOCKED", blockers=[reason]) for d in ("LONG", "SHORT")],
    )


def _side(arm, closes, five, fifteen, higher, costs, cap, boundary, rule_sha256, sign):
    tick = costs.tick
    last, previous = five[-1], five[-2]
    entry = closes[-1]
    votes = (higher.week.vote, higher.day.vote, fifteen.vote)
    reasons = []
    if votes.count(sign) < 2:
        reasons.append("NO_TWO_FRAME_MAJORITY")
    if sign * (entry - closes[-2]) <= 0:
        reasons.append("ONE_MINUTE_NOT_CONFIRMED")
    near = last.low if sign == 1 else last.high
    if arm == PULLBACK:
        if sign * (previous.close - near) < tick or sign * (entry - previous.close) <= 0:
            reasons.append("NO_FIVE_MINUTE_RESUMPTION")
    else:
        level = max(b.high for b in five[:-1]) if sign == 1 else min(b.low for b in five[:-1])
        if sign * (entry - level) < tick:
            reasons.append("NO_FIVE_MINUTE_BREAKOUT")
    width = (fifteen.high - fifteen.low) / tick
    half = min(4, max(1, int((width / 8).to_integral_value(rounding=ROUND_CEILING))))
    distance = max(sign * (entry - near) + tick, (half + 2) * tick)
    stop, target = entry - sign * distance, entry + sign * 2 * distance
    worst = entry + sign * half * tick
    if min(stop, target, entry - half * tick) <= tick:
        reasons.append("INVALID_PROTECTION_GEOMETRY")
    loss = -costs.net(sign, worst, stop)
    reward = costs.net(sign, worst, target)
    if not 0 < loss <= cap:
        reasons.append("STRUCTURAL_STOP_EXCEEDS_RISK_CAP")
    if reward <= 0:
        reasons.append("TARGET_DOES_NOT_COVER_STRESSED_COSTS")
    return dict(
        strategy=arm,
        direction="LONG" if sign == 1 else "SHORT",
        status="NO_CANDIDATE" if reasons else "TRIGGERED",
        blockers=reasons,
        trigger=str(entry),
        entry_lower=str(entry - half * tick),
        entry_upper=str(entry + half * tick),
        continuation_allowance_ticks=half,
        maximum_spread_ticks=2,
        stop=str(stop),
        target=str(target),
        quantity="1",
        exit_deadline=(boundary + HORIZON).isoformat(),
        expires_at=(boundary + TTL).isoformat(),
        estimated_stressed_stop_loss_cny=str(loss),
        estimated_stressed_target_net_cny=str(reward),
        rule_sha256=rule_sha256,
        range_ticks=str(width),
        sample_count=MINUTES,
        frames=dict(
            last_closed_minute=boundary.isoformat(),
            one_minute_change_ticks=str((entry - closes[-2]) / tick),
            five_minute_change_ticks=str((entry - previous.close) / tick),
            fifteen_minute_vote=fifteen.vote,
            day_vote=higher.day.vote,
            week_vote=higher.week.vote,
            previous_trading_day=higher.previous_date.isoformat(),
            completed_week=[higher.week_start.isoformat(), higher.week_end.isoformat()],
            days_in_week=higher.trading_days,
        ),
    )


def propose(
    arm: str,
    minutes: Sequence[Candle],
    higher: Background,
    costs: Economics,
    cap: Decimal,
    at: datetime,
    phase_start: datetime,
    phase_end: datetime,
    rule_sha256: str,
) -> dict[str, Any]:
    """The same deterministic proposal is evaluated in the study and on an eligible snapshot."""
    if arm not in ARMS or not rule_sha256 or not cap.is_finite() or cap <= 0:
        return blocked("INVALID_PROPOSAL_INPUT", at.isoformat(), arm)
    boundary = at.replace(second=0, microsecond=0)
    if any(t.utcoffset() is None for t in (at, phase_start, phase_end)) or boundary + HORIZON >= phase_end:
        return blocked("INSUFFICIENT_PHASE_TIME", at.isoformat(), arm)
    elapsed = boundary - phase_start
    if elapsed < timedelta(minutes=MINUTES) or elapsed % timedelta(minutes=10):
        return blocked("OFF_SCREENED_MINUTE", at.isoformat(), arm)
    if len(minutes) != MINUTES or not all(b.valid(costs.tick) for b in minutes):
        return blocked("INVALID_MINUTE_BARS", at.isoformat(), arm)
    five = [combine(minutes[i : i + 5]) for i in range(MINUTES - 15, MINUTES, 5)]
    # At :40 use the completed :15–:30 bar, never part of the :30–:45 bar.
    offset = int(elapsed // timedelta(minutes=1)) % 15
    right = MINUTES - offset
    fifteen = combine(minutes[right - 15 : right])
    if min(b.volume for b in (minutes[-1], *five, fifteen, higher.day, higher.week)) <= 0:
        return blocked("NO_TRADED_VOLUME", at.isoformat(), arm)
    items = [
        _side(
            arm, (minutes[-2].close, minutes[-1].close), five, fifteen, higher, costs, cap, boundary, rule_sha256, sign
        )
        for sign in (1, -1)
    ]
    hits = [item for item in items if not item["blockers"]]
    return dict(
        version=VERSION,
        strategy=arm,
        snapshot_at=at.isoformat(),
        execution_authority=False,
        evaluations=items,
        candidate=hits[0] if len(hits) == 1 else None,
    )
