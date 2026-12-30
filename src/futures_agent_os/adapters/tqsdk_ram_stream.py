"""Persistent read-only Tq subscription with bounded RAM and no quote storage.

Only admitted fresh source changes reach the consumer. The consumer owns any
research decision and selected evidence persistence; this adapter grants no
simulation or routing authority.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import time

from futures_agent_os.shared_kernel import RecordedAt

from .tqsdk_quotes import (
    TqQuoteError,
    TqFutureQuoteError,
    TqQuoteFact,
    _MAIN,
    _QuoteApi,
    _credentials,
    _identity,
    _quote_payload,
    _quote_values,
    _sdk_api,
    normalize_tq_quote,
)
from .tqsdk_use_admission import TqSourceUseGrant, TqUse


def research_grant_for(
    symbol: str,
    grants: tuple[TqSourceUseGrant, ...],
    at: datetime,
    *,
    retain_source_evidence: bool = True,
) -> TqSourceUseGrant:
    """Require reviewed research and selected source-evidence retention rights."""
    exchange, variety, _ = _identity(symbol)
    scope = f"{exchange.value}.{variety}"
    matches = tuple(g for g in grants if scope in g.varieties)
    if len(matches) != 1:
        raise TqQuoteError("pilot requires exactly one source grant per variety")
    grant = matches[0]
    required = {TqUse.RESEARCH}
    if retain_source_evidence:
        required.add(TqUse.LOCAL_RAW_RETENTION)
    if not required.issubset(grant.allowed_uses):
        raise TqQuoteError("pilot requires research and selected evidence retention rights")
    as_of = RecordedAt.from_datetime(at)
    if not grant.recorded_at.value <= as_of.value < grant.effective_until.value:
        raise TqQuoteError("pilot source grant is not effective")
    return grant


def stream_tq_research_quotes(
    symbols: tuple[str, ...],
    *,
    grants: tuple[TqSourceUseGrant, ...],
    on_quote: Callable[[TqQuoteFact], None],
    on_status: Callable[[str, str], None] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    duration_seconds: float | None = None,
    max_age_seconds: int = 30,
    retry_small_future_quotes: bool = False,
    retain_source_evidence: bool = True,
    account: str | None = None,
    password: str | None = None,
    api_factory: Callable[[str, str], _QuoteApi] = _sdk_api,
) -> int:
    """Keep one source session open until stopped; hold at most one fact/symbol.

    ``duration_seconds=None`` is an intentional persistent foreground run.
    Source trouble is reported as transitions, never interpreted as market
    closure. Credentials and provider exception text never enter status events.
    A rollover or source chronology conflict stops the loop for operator review.
    """
    if not symbols or len(symbols) != len(set(symbols)):
        raise TqQuoteError("pilot requires unique symbols")
    if duration_seconds is not None and duration_seconds <= 0:
        raise TqQuoteError("pilot duration must be positive")
    if max_age_seconds < 1:
        raise TqQuoteError("pilot freshness must be positive")
    if type(retry_small_future_quotes) is not bool:
        raise TqQuoteError("small future quote reread opt-in must be boolean")
    if type(retain_source_evidence) is not bool:
        raise TqQuoteError("source evidence retention opt-in must be boolean")
    now = datetime.now(UTC)
    for symbol in symbols:
        research_grant_for(symbol, grants, now, retain_source_evidence=retain_source_evidence)
    resolved_account, resolved_password = _credentials(account, password)
    try:
        api = api_factory(resolved_account, resolved_password)
    except Exception:
        raise TqQuoteError("TqSdk initialization failed") from None
    latest: dict[str, TqQuoteFact] = {}
    statuses: dict[str, str] = {}
    count = 0
    end = None if duration_seconds is None else time.monotonic() + duration_seconds

    def status(symbol: str, value: str) -> None:
        if statuses.get(symbol) != value:
            statuses[symbol] = value
            if on_status is not None:
                on_status(symbol, value)

    try:
        references = {symbol: api.get_quote(symbol) for symbol in symbols}
        while not should_stop() and (end is None or time.monotonic() < end):
            acquired = datetime.now(UTC)
            retry_at: datetime | None = None
            for symbol, ref in references.items():
                if retry_small_future_quotes:
                    acquired = datetime.now(UTC)  # Actual read time for this current SDK reference.
                research_grant_for(symbol, grants, acquired, retain_source_evidence=retain_source_evidence)
                if not ref.datetime or (_MAIN.fullmatch(symbol) and not ref.underlying_symbol):
                    status(symbol, "WAITING_FOR_SOURCE")
                    continue
                try:
                    fact = normalize_tq_quote(
                        symbol,
                        _quote_payload(ref, include_daily_limits=True),
                        acquired_at=acquired,
                        max_age_seconds=max_age_seconds,
                        require_daily_limits=True,
                    )
                except TqQuoteError as error:
                    if (
                        retry_small_future_quotes
                        and isinstance(error, TqFutureQuoteError)
                        and 0 < error.lead_seconds <= 0.100
                    ):
                        retry_at = error.source_time if retry_at is None else min(retry_at, error.source_time)
                        continue  # Bounded pending reread is not an availability transition.
                    status(symbol, "SOURCE_UNAVAILABLE:" + str(error))
                    continue
                previous = latest.get(symbol)
                if previous is not None:
                    if fact.actual_contract != previous.actual_contract:
                        raise TqQuoteError("pilot actual contract changed; restart after reviewing contract rules")
                    if fact.source_time < previous.source_time:
                        raise TqQuoteError("pilot source timestamp moved backward")
                    if fact.source_time == previous.source_time:
                        if _quote_values(fact) != _quote_values(previous):
                            raise TqQuoteError("pilot quote changed without new source timestamp")
                        status(symbol, "SOURCE_CURRENT")
                        continue
                status(symbol, "SOURCE_CURRENT")
                on_quote(fact)
                latest[symbol] = fact
                count += 1
            remaining = 1.0 if end is None else min(1.0, max(0.0, end - time.monotonic()))
            if remaining:
                if retry_at is not None:
                    until_source = (retry_at - datetime.now(UTC)).total_seconds()
                    if until_source <= 0:
                        # Another symbol's consumer may have crossed this time.
                        # Reread current references before asking SDK for a newer update.
                        if not should_stop():
                            time.sleep(min(0.001, remaining))
                        continue
                    remaining = min(remaining, 0.100, max(0.001, until_source))
                waiting_started = time.monotonic() if retry_at is not None else None
                api.wait_update(deadline=time.time() + remaining)
                # Some SDK calls return early for unrelated updates. A positive
                # bounded floor prevents a zero-progress spin, without holding
                # the source until the future timestamp or caching its payload.
                if retry_at is not None and waiting_started is not None and not should_stop():
                    floor = 0.001 - (time.monotonic() - waiting_started)
                    floor = min(floor, max(0.0, (retry_at - datetime.now(UTC)).total_seconds()))
                    if end is not None:
                        floor = min(floor, max(0.0, end - time.monotonic()))
                    if floor > 0:
                        time.sleep(floor)
        return count
    except TqQuoteError:
        raise
    except Exception:
        raise TqQuoteError("pilot source or consumer failed") from None
    finally:
        try:
            api.close()
        except Exception:
            raise TqQuoteError("TqSdk close failed") from None
