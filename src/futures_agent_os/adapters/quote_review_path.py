"""Short-lived adverse and favorable extrema during a simulation review.

No raw feed archive. Keep cumulative bounds for the last three owner cuts
(the ingress Q4 ring), at most sixteen pending cutoffs per instrument.
This additional veto can never authorize an order or affect exits.
"""

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from threading import RLock

from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.reference_market_data import MarketSnapshot
from futures_agent_os.shared_kernel import RecordedAt


def _terms(market: MarketSnapshot) -> tuple[object, ...]:
    """Only the economics used by candidate sizing and the cost screen."""
    rule = market.rule_resolution.rule
    return (rule.tick_size.amount, rule.multiplier.amount, rule.fees.open_fee, rule.fees.close_today_fee)


@dataclass(frozen=True, slots=True)
class _Bounds:
    ending_ref: str
    at: datetime
    min_bid: Decimal
    max_bid: Decimal
    min_ask: Decimal
    max_ask: Decimal
    gap: bool
    terms_changed: bool


@dataclass(slots=True)
class _Watch:
    cutoff: datetime
    anchor: str
    terms: tuple[object, ...]
    ends: deque[_Bounds] = field(default_factory=lambda: deque(maxlen=3))
    incomplete: bool = False

    def include(self, market: MarketSnapshot) -> None:
        at = market.as_of.value
        if at <= self.cutoff:
            return
        ref = market.expected_content_sha256
        prev = self.ends[-1] if self.ends else None
        if prev and prev.ending_ref == ref:
            return
        book = market.active_observations[-1]
        if book.event_time.value <= self.cutoff:
            return
        if (
            book.bid_price is None
            or book.ask_price is None
            or book.bid_size is None
            or book.ask_size is None
            or min(Decimal(book.bid_size.amount), Decimal(book.ask_size.amount)) < 1
            or not book.event_time.value <= book.available_time.value <= at
        ):
            self.incomplete = True
            return
        bid, ask = Decimal(book.bid_price.amount), Decimal(book.ask_price.amount)
        if not 0 < bid <= ask:
            self.incomplete = True
            return
        gap = at - (prev.at if prev else self.cutoff) > timedelta(seconds=30)
        self.ends.append(
            _Bounds(
                ref,
                at,
                min(bid, prev.min_bid) if prev else bid,
                max(bid, prev.max_bid) if prev else bid,
                min(ask, prev.min_ask) if prev else ask,
                max(ask, prev.max_ask) if prev else ask,
                self.incomplete or gap or bool(prev and prev.gap),
                _terms(market) != self.terms or bool(prev and prev.terms_changed),
            )
        )


class QuoteReviewPath:
    def __init__(self) -> None:
        self._lock = RLock()
        self._windows: dict[str, deque[_Watch]] = {}

    def start(
        self, instrument: str, cutoff: datetime, source: MarketSnapshot, history: Iterable[MarketSnapshot]
    ) -> None:
        with self._lock:
            windows = self._windows.setdefault(instrument, deque(maxlen=16))
            if any(w.cutoff == cutoff for w in windows):
                return
            watch = _Watch(cutoff, "q4:" + source.expected_content_sha256, _terms(source))
            for item in history:
                watch.include(item)
            windows.append(watch)

    def observe(self, instrument: str, market: MarketSnapshot) -> None:
        with self._lock:
            windows = self._windows.get(instrument)
            if not windows:
                return
            for watch in tuple(windows):
                if market.as_of.value >= watch.cutoff + timedelta(minutes=5):
                    windows.remove(watch)
                else:
                    watch.include(market)

    def validate(self, intent: FullTradeIntent, market: MarketSnapshot, now: RecordedAt) -> None:
        plan = intent.plan
        p = plan.protection
        with self._lock:
            bounds = next(
                (
                    item
                    for w in self._windows.get(plan.instrument, ())
                    if w.cutoff == plan.created_at.value and w.anchor == p.source_ref
                    for item in w.ends
                    if item.ending_ref == market.expected_content_sha256
                ),
                None,
            )
        book = market.active_observations[-1]
        if (
            book.bid_price is None
            or book.ask_price is None
            or book.bid_size is None
            or book.ask_size is None
            or min(Decimal(book.bid_size.amount), Decimal(book.ask_size.amount)) < 1
        ):
            raise ValueError("DEFER:QUOTE_REVIEW_LIQUIDITY_MISSING")
        if (
            bounds is None
            or bounds.at != market.as_of.value
            or not bounds.at <= now.value < plan.expires_at.value
            or p.take_profit_price is None
        ):
            raise ValueError("DEFER:QUOTE_REVIEW_PATH_UNAVAILABLE")
        if bounds.gap or now.value - bounds.at > timedelta(seconds=30):
            raise ValueError("DEFER:QUOTE_REVIEW_PATH_GAP")
        if bounds.terms_changed:
            raise ValueError("DEFER:QUOTE_REVIEW_ECONOMICS_CHANGED")
        long = plan.direction.value == "LONG"
        stop_hit = bounds.min_bid <= p.stop_price if long else bounds.max_ask >= p.stop_price
        target_hit = bounds.max_bid >= p.take_profit_price if long else bounds.min_ask <= p.take_profit_price
        if stop_hit:
            raise ValueError("DEFER:STOP_BEFORE_ENTRY")
        if target_hit:
            raise ValueError("DEFER:TARGET_BEFORE_ENTRY")
        tick = Decimal(market.rule_resolution.rule.tick_size.amount)
        if not tick <= Decimal(book.ask_price.amount) - Decimal(book.bid_price.amount) <= 2 * tick:
            raise ValueError("DEFER:QUOTE_REVIEW_SPREAD_OUT_OF_RANGE")
