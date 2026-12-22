"""Read-only current-contract metadata candidates, never authoritative rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re
import time
from typing import Callable, Mapping

from futures_agent_os.reference_market_data import Exchange

from .tqsdk_quotes import TqQuoteError, _QuoteApi, _identity, _quote_payload, _sdk_api, normalize_tq_quote


_CLOCK = re.compile(r"^(\d{2}):(\d{2}):(\d{2})$")
_RULE_GAPS = (
    "source_data_use_terms",
    "physical_underlying_unit",
    "complete_margin_rates",
    "open_close_close_today_fee_schedule",
    "dated_trading_calendar",
    "last_trading_date_and_delivery_restrictions",
    "position_and_daily_open_close_limits",
    "offset_eligibility",
)


@dataclass(frozen=True, slots=True)
class TqContractMetadataCandidate:
    requested_symbol: str
    actual_contract: str
    source_time: datetime
    acquired_at: datetime
    price_tick: Decimal
    price_decs: int
    volume_multiple: int
    lower_limit: Decimal
    upper_limit: Decimal
    min_limit_order_volume: int
    expire_at: datetime
    sessions: tuple[tuple[str, str, str], ...]
    delivery_year: int | None = None
    delivery_month: int | None = None
    position_limit: int | None = None
    open_limit: int | None = None
    max_limit_order_volume: int | None = None

    def to_dict(self) -> dict[str, object]:
        values: dict[str, object] = {
            "requested_symbol": self.requested_symbol,
            "actual_contract": self.actual_contract,
            "source_time": self.source_time.isoformat(),
            "acquired_at": self.acquired_at.isoformat(),
            "price_tick": str(self.price_tick),
            "price_decs": self.price_decs,
            "volume_multiple": self.volume_multiple,
            "lower_limit": str(self.lower_limit),
            "upper_limit": str(self.upper_limit),
            "min_limit_order_volume": self.min_limit_order_volume,
            "expire_at": self.expire_at.isoformat(),
            "sessions": [list(session) for session in self.sessions],
            "delivery_year": self.delivery_year,
            "delivery_month": self.delivery_month,
            "position_limit": self.position_limit,
            "open_limit": self.open_limit,
            "max_limit_order_volume": self.max_limit_order_volume,
            "source_ref": "tqsdk:contract-metadata:v2",
            "unresolved_rule_fields": list(_RULE_GAPS),
            "rules_eligible": False,
            "decision_eligible": False,
            "execution_authority": False,
        }
        encoded = json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        values["content_sha256"] = hashlib.sha256(encoded).hexdigest()
        return values


def _positive_decimal(value: object, field: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise TqQuoteError(f"{field} is unavailable")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise TqQuoteError(f"{field} is not numeric") from error
    if not result.is_finite() or result <= 0:
        raise TqQuoteError(f"{field} is not positive and finite")
    return result


def _positive_int(value: object, field: str) -> int:
    number = _positive_decimal(value, field)
    if number != number.to_integral_value():
        raise TqQuoteError(f"{field} must be an integer")
    return int(number)


def _optional_positive_int(value: object, field: str) -> int | None:
    if value is None:
        return None
    return _positive_int(value, field)


def _clock_seconds(value: object, *, night: bool) -> int:
    if not isinstance(value, str):
        raise TqQuoteError("trading session time must be text")
    match = _CLOCK.fullmatch(value)
    if match is None:
        raise TqQuoteError("trading session time is malformed")
    hour, minute, second = (int(part) for part in match.groups())
    if hour > (47 if night else 23) or minute > 59 or second > 59:
        raise TqQuoteError("trading session time is invalid")
    return hour * 3600 + minute * 60 + second


def _sessions(raw: object) -> tuple[tuple[str, str, str], ...]:
    if not isinstance(raw, Mapping):
        raise TqQuoteError("trading sessions are unavailable")
    result: list[tuple[str, str, str]] = []
    for kind in ("day", "night"):
        periods = raw.get(kind)
        if not isinstance(periods, list):
            raise TqQuoteError("trading session periods are unavailable")
        previous_end = -1
        for period in periods:
            if not isinstance(period, (list, tuple)) or len(period) != 2:
                raise TqQuoteError("trading session period is malformed")
            start, end = period
            start_seconds = _clock_seconds(start, night=kind == "night")
            end_seconds = _clock_seconds(end, night=kind == "night")
            if start_seconds >= end_seconds or start_seconds < previous_end:
                raise TqQuoteError("trading sessions are empty or overlapping")
            previous_end = end_seconds
            result.append((kind, start, end))
    if not result:
        raise TqQuoteError("trading sessions are empty")
    return tuple(result)


def normalize_tq_contract_metadata(
    requested_symbol: str,
    actual_contract: str,
    raw: Mapping[str, object],
    *,
    acquired_at: datetime,
    max_age_seconds: int = 120,
) -> TqContractMetadataCandidate:
    """Validate provider metadata without manufacturing a complete rule set."""

    source_quote = normalize_tq_quote(actual_contract, raw, acquired_at=acquired_at, max_age_seconds=max_age_seconds)
    requested_exchange, requested_variety, _ = _identity(requested_symbol)
    actual_exchange, actual_variety, actual_is_main = _identity(actual_contract)
    if actual_is_main or requested_exchange is not actual_exchange or requested_variety != actual_variety:
        raise TqQuoteError("metadata actual contract differs from requested variety")
    if raw.get("instrument_id") != actual_contract:
        raise TqQuoteError("metadata instrument_id differs from actual contract")
    if raw.get("exchange_id") != actual_exchange.value:
        raise TqQuoteError("metadata exchange_id differs from actual contract")
    product_id = raw.get("product_id")
    if not isinstance(product_id, str) or product_id.upper() != actual_variety:
        raise TqQuoteError("metadata product_id differs from actual variety")
    if raw.get("ins_class") != "FUTURE" or raw.get("expired") is not False:
        raise TqQuoteError("metadata is not a currently listed future")
    tick = _positive_decimal(raw.get("price_tick"), "price_tick")
    price_decs = raw.get("price_decs")
    if isinstance(price_decs, bool) or not isinstance(price_decs, int) or not 0 <= price_decs <= 18:
        raise TqQuoteError("price_decs is invalid")
    if tick != tick.quantize(Decimal(1).scaleb(-price_decs)):
        raise TqQuoteError("price_tick exceeds declared price_decs")
    multiplier = _positive_int(raw.get("volume_multiple"), "volume_multiple")
    lower = _positive_decimal(raw.get("lower_limit"), "lower_limit")
    upper = _positive_decimal(raw.get("upper_limit"), "upper_limit")
    if lower >= upper:
        raise TqQuoteError("contract price limits are reversed")
    if lower % tick != 0 or upper % tick != 0:
        raise TqQuoteError("contract price limits are not tick aligned")
    minimum = _positive_int(raw.get("min_limit_order_volume"), "min_limit_order_volume")
    maximum = _optional_positive_int(raw.get("max_limit_order_volume"), "max_limit_order_volume")
    if maximum is not None and maximum < minimum:
        raise TqQuoteError("maximum limit-order volume is below minimum")
    position_limit = _optional_positive_int(raw.get("position_limit"), "position_limit")
    open_limit = _optional_positive_int(raw.get("open_limit"), "open_limit")
    delivery_year = _optional_positive_int(raw.get("delivery_year"), "delivery_year")
    delivery_month = _optional_positive_int(raw.get("delivery_month"), "delivery_month")
    if (delivery_year is None) != (delivery_month is None):
        raise TqQuoteError("delivery year and month must be supplied together")
    if delivery_year is not None and delivery_month is not None:
        if not 1 <= delivery_month <= 12:
            raise TqQuoteError("delivery month is invalid")
        contract_month = actual_contract.rsplit(".", 1)[1][len(actual_variety) :]
        if int(contract_month[-2:]) != delivery_month:
            raise TqQuoteError("delivery month differs from contract code")
        year_digits = 1 if actual_exchange is Exchange.CZCE else 2
        if delivery_year % (10**year_digits) != int(contract_month[:-2]):
            raise TqQuoteError("delivery year differs from contract code")
    raw_expiry = raw.get("expire_datetime")
    if isinstance(raw_expiry, bool) or not isinstance(raw_expiry, (int, float)) or not math.isfinite(raw_expiry):
        raise TqQuoteError("contract expiry is unavailable")
    try:
        expiry = datetime.fromtimestamp(raw_expiry, UTC)
    except (OverflowError, OSError, ValueError) as error:
        raise TqQuoteError("contract expiry is invalid") from error
    if expiry <= source_quote.acquired_at:
        raise TqQuoteError("contract is past its acquisition expiry")
    sessions = _sessions(raw.get("trading_time"))
    return TqContractMetadataCandidate(
        requested_symbol,
        actual_contract,
        source_quote.source_time,
        source_quote.acquired_at,
        tick,
        price_decs,
        multiplier,
        lower,
        upper,
        minimum,
        expiry,
        sessions,
        delivery_year,
        delivery_month,
        position_limit,
        open_limit,
        maximum,
    )


def _incomplete_subscription_quote(error: TqQuoteError) -> bool:
    """Retry subscription population only; never weaken accepted quote facts."""
    return str(error) == "quote is future-dated or stale" or str(error) in {
        f"{field} {reason}"
        for field in ("last_price", "bid_price1", "ask_price1", "bid_volume1", "ask_volume1")
        for reason in ("is missing", "is not finite and valid")
    }


def read_tq_contract_metadata(
    requested_symbol: str,
    *,
    timeout_seconds: int = 10,
    max_age_seconds: int = 120,
    account: str | None = None,
    password: str | None = None,
    api_factory: Callable[[str, str], _QuoteApi] = _sdk_api,
) -> TqContractMetadataCandidate:
    """Read one current actual contract and its candidate metadata only."""

    if timeout_seconds < 1 or max_age_seconds < 1:
        raise TqQuoteError("metadata probe requires positive timeout and freshness")
    _, _, is_main = _identity(requested_symbol)
    from .tqsdk_quotes import _credentials

    account, password = _credentials(account, password)
    try:
        api = api_factory(account, password)
    except Exception:
        raise TqQuoteError("TqSdk initialization failed") from None
    try:
        deadline = time.time() + timeout_seconds
        main_ref = api.get_quote(requested_symbol)
        while True:
            if main_ref.datetime and (not is_main or main_ref.underlying_symbol):
                try:
                    main_fact = normalize_tq_quote(
                        requested_symbol,
                        _quote_payload(main_ref),
                        acquired_at=datetime.now(UTC),
                        max_age_seconds=max_age_seconds,
                    )
                    break
                except TqQuoteError as error:
                    if not _incomplete_subscription_quote(error):
                        raise
            if time.time() >= deadline or not api.wait_update(deadline=deadline):
                raise TqQuoteError("TqSdk main metadata subscription timed out")
        actual_ref = api.get_quote(main_fact.actual_contract)
        # A newly resolved actual contract needs its own bounded subscription
        # window; the main-contract feed may have consumed the first one.
        deadline = time.time() + timeout_seconds
        while not actual_ref.datetime or not getattr(actual_ref, "instrument_id", None):
            if not api.wait_update(deadline=deadline):
                raise TqQuoteError("TqSdk actual contract metadata timed out")
        if is_main and main_ref.underlying_symbol != main_fact.actual_contract:
            raise TqQuoteError("main actual contract changed during metadata probe")
        trading_time = getattr(actual_ref, "trading_time", None)
        raw = _quote_payload(actual_ref)
        raw.update(
            {
                key: getattr(actual_ref, key, None)
                for key in (
                    "instrument_id",
                    "exchange_id",
                    "product_id",
                    "ins_class",
                    "expired",
                    "price_tick",
                    "price_decs",
                    "volume_multiple",
                    "lower_limit",
                    "upper_limit",
                    "min_limit_order_volume",
                    "expire_datetime",
                    "delivery_year",
                    "delivery_month",
                    "position_limit",
                    "open_limit",
                    "max_limit_order_volume",
                )
            }
        )
        raw["trading_time"] = {
            "day": getattr(trading_time, "day", None),
            "night": getattr(trading_time, "night", None),
        }
        while True:
            try:
                return normalize_tq_contract_metadata(
                    requested_symbol,
                    main_fact.actual_contract,
                    raw,
                    acquired_at=datetime.now(UTC),
                    max_age_seconds=max_age_seconds,
                )
            except TqQuoteError as error:
                if not _incomplete_subscription_quote(error):
                    raise
                if time.time() >= deadline or not api.wait_update(deadline=deadline):
                    raise TqQuoteError("TqSdk actual contract metadata timed out") from None
                raw.update(_quote_payload(actual_ref))
    except TqQuoteError:
        raise
    except Exception:
        raise TqQuoteError("TqSdk contract metadata transport failed") from None
    finally:
        try:
            api.close()
        except Exception:
            raise TqQuoteError("TqSdk close failed") from None
