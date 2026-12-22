"""Bounded, read-only projection of consumed Q4 quote marks for Bot research."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, RowMapping, text

from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError, _identity


_MAX_ROWS = 10_000
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class QuoteHistoryError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _five_minute_start(value: datetime) -> datetime:
    return value.replace(minute=value.minute - value.minute % 5, second=0, microsecond=0)


def quote_history(
    connection: Connection,
    *,
    instrument: str,
    as_of: str | None = None,
    trading_date: str | None = None,
    lookback_minutes: int = 120,
    max_records: int = 100,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read a single actual contract and trading date in (start, cutoff].

    Midpoint bars summarize sampled bid/ask quotes, never transactions. The
    explicit row ceiling rejects dense windows instead of publishing partial bars.
    """
    try:
        _, _, is_main = _identity(instrument)
    except (TqQuoteError, TypeError) as exc:
        raise QuoteHistoryError("INVALID_INSTRUMENT", "instrument must be an exact listed futures contract") from exc
    if is_main:
        raise QuoteHistoryError("INVALID_INSTRUMENT", "instrument must be an exact listed futures contract")
    if type(lookback_minutes) is not int or not 5 <= lookback_minutes <= 360:
        raise QuoteHistoryError("INVALID_HISTORY_WINDOW", "lookback-minutes must be 5-360")
    if type(max_records) is not int or not 1 <= max_records <= 200:
        raise QuoteHistoryError("INVALID_HISTORY_LIMIT", "max-records must be 1-200")
    if as_of is None:
        cutoff = now or datetime.now(UTC)
    else:
        try:
            cutoff = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        except ValueError as exc:
            raise QuoteHistoryError("INVALID_AS_OF", "as-of must be a timezone-aware ISO 8601 timestamp") from exc
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise QuoteHistoryError("INVALID_AS_OF", "as-of must be a timezone-aware ISO 8601 timestamp")
    cutoff = cutoff.astimezone(UTC)
    if cutoff > (now or datetime.now(UTC)).astimezone(UTC):
        raise QuoteHistoryError("INVALID_AS_OF", "as-of cannot be in the future")
    if trading_date is not None:
        try:
            if not _DATE.fullmatch(trading_date) or date.fromisoformat(trading_date).isoformat() != trading_date:
                raise ValueError("noncanonical date")
            day: date | None = date.fromisoformat(trading_date)
        except (ValueError, TypeError) as exc:
            raise QuoteHistoryError("INVALID_TRADING_DATE", "trading-date must be YYYY-MM-DD") from exc
    else:
        day = None
    start = cutoff - timedelta(minutes=lookback_minutes)
    key = {"instrument": instrument.upper(), "start": start, "cutoff": cutoff}
    if day is None:
        day = connection.execute(
            text("""SELECT m.trading_date FROM fao.grok_simulation_market_mark m
            JOIN fao.grok_simulation_market_event e USING (snapshot_id)
            WHERE m.instrument=:instrument AND m.as_of>:start AND m.as_of<=:cutoff
            AND e.status='CONSUMED' AND e.processed_at<=:cutoff
            ORDER BY m.as_of DESC,m.consume_seq DESC LIMIT 1"""),
            key,
        ).scalar_one_or_none()
    rows: list[RowMapping] = []
    if day is not None:
        rows = list(
            connection.execute(
                text("""SELECT m.snapshot_id,m.consume_seq,m.as_of,m.bid_price,m.ask_price
            FROM fao.grok_simulation_market_mark m
            JOIN fao.grok_simulation_market_event e USING (snapshot_id)
            WHERE m.instrument=:instrument AND m.trading_date=:day AND m.as_of>:start AND m.as_of<=:cutoff
            AND e.status='CONSUMED' AND e.processed_at<=:cutoff
            ORDER BY m.as_of,m.consume_seq LIMIT 10001"""),
                {**key, "day": day},
            )
            .mappings()
            .all()
        )
    if len(rows) > _MAX_ROWS:
        raise QuoteHistoryError("HISTORY_DENSITY_LIMIT", "window has over 10000 quotes; shorten lookback")

    buckets: dict[datetime, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    previous: datetime | None = None
    max_gap = 0
    for row in rows:
        when = row["as_of"].astimezone(UTC)
        bid = Decimal(row["bid_price"])
        ask = Decimal(row["ask_price"])
        midpoint = (bid + ask) / 2
        if previous is not None:
            max_gap = max(max_gap, int((when - previous).total_seconds()))
        previous = when
        bucket_start = _five_minute_start(when)
        if bucket_start not in buckets:
            buckets[bucket_start] = {
                "start_at": _iso(bucket_start),
                "sample_count": 0,
                "partial_window": bucket_start < start or bucket_start + timedelta(minutes=5) > cutoff,
                "first_as_of": _iso(when),
                "last_as_of": _iso(when),
                "midpoint_open": str(midpoint),
                "midpoint_high": str(midpoint),
                "midpoint_low": str(midpoint),
                "midpoint_close": str(midpoint),
            }
        bucket = buckets[bucket_start]
        bucket["sample_count"] += 1
        bucket["last_as_of"] = _iso(when)
        bucket["midpoint_high"] = str(max(Decimal(bucket["midpoint_high"]), midpoint))
        bucket["midpoint_low"] = str(min(Decimal(bucket["midpoint_low"]), midpoint))
        bucket["midpoint_close"] = str(midpoint)
        records.append(
            {
                "snapshot_id": f"market_snapshot_{row['snapshot_id']}",
                "as_of": _iso(when),
                "bid_price": str(bid),
                "ask_price": str(ask),
                "midpoint": str(midpoint),
            }
        )
    all_bucket_starts = []
    cursor = _five_minute_start(start)
    while cursor < cutoff:
        all_bucket_starts.append(cursor)
        cursor += timedelta(minutes=5)
    if buckets and max(buckets) == cutoff:
        all_bucket_starts.append(cutoff)
    missing = [_iso(bucket_start) for bucket_start in all_bucket_starts if bucket_start not in buckets]
    return {
        "instrument": instrument.upper(),
        "trading_date": None if day is None else day.isoformat(),
        "window": {"start_exclusive": _iso(start), "as_of_inclusive": _iso(cutoff)},
        "source": "consumed_q4_bid_ask_marks",
        "aggregation": "sampled_quote_midpoint_ohlc_proxy",
        "is_trade_bar": False,
        "has_volume_or_open_interest": False,
        "sample_count": len(rows),
        "first_as_of": None if not rows else _iso(rows[0]["as_of"]),
        "last_as_of": None if not rows else _iso(rows[-1]["as_of"]),
        "coverage": {
            "five_minute_buckets": len(all_bucket_starts),
            "observed_buckets": len(buckets),
            "empty_buckets": len(missing),
            "empty_bucket_starts": missing,
            "max_sample_gap_seconds": max_gap if len(rows) >= 2 else None,
            "last_sample_age_seconds_at_cutoff": None if not rows else (cutoff - rows[-1]["as_of"]).total_seconds(),
            "last_sample_over_30_seconds_old": None if not rows else cutoff - rows[-1]["as_of"] > timedelta(seconds=30),
        },
        "five_minute_midpoint_proxy": list(buckets.values()),
        "records": records[-max_records:],
        "records_truncated": len(records) > max_records,
        "execution_authority": False,
    }
