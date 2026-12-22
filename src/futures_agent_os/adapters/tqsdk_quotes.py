"""Read-only TqSdk quote boundary; never creates or routes orders.

The returned fact is deliberately not a MarketObservation or an execution
permission. Dataset licensing, registry/rule resolution and purpose-specific
quality gates must be applied by their owners before simulation decisions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import contextlib
import io
import os
import re
import stat
import time
import tomllib
from pathlib import Path
from typing import Callable, Mapping, Protocol
from zoneinfo import ZoneInfo

from futures_agent_os.reference_market_data import Exchange
from futures_agent_os.shared_kernel.observability import JsonValue


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_MAIN = re.compile(r"^KQ\.m@([A-Z]+)\.([A-Za-z]{1,3})$")
_CONTRACT = re.compile(r"^([A-Z]+)\.([A-Za-z]{1,3})([0-9]{3,4})$")
_DELIVERY_LENGTH = {Exchange.CZCE: 3, Exchange.SHFE: 4, Exchange.DCE: 4, Exchange.CFFEX: 4, Exchange.INE: 4}


class TqQuoteError(ValueError):
    """A source fact cannot be safely admitted even for a read-only probe."""


class TqFutureQuoteError(TqQuoteError):
    """Same rejection, with parsed time available to a bounded reread scheduler."""

    def __init__(self, source_time: datetime, acquired_at: datetime) -> None:
        super().__init__("quote is future-dated or stale")
        self.source_time = source_time
        self.lead_seconds = (source_time - acquired_at).total_seconds()


def load_tq_credentials(path: Path) -> tuple[str, str]:
    """Read an explicitly selected, private new-project credential file."""

    try:
        if path.is_symlink():
            raise RuntimeError("TqSdk credential file must not be a symlink")
        mode = path.stat().st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) & 0o077:
            raise RuntimeError("TqSdk credential file must be private (mode 0600)")
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        section = data.get("tqsdk")
        if not isinstance(section, dict):
            raise RuntimeError("TqSdk credential section is missing")
        account, password = section.get("account"), section.get("password")
        if not isinstance(account, str) or not account.strip() or not isinstance(password, str) or not password.strip():
            raise RuntimeError("TqSdk credentials are missing")
        return account, password
    except OSError, UnicodeError, tomllib.TOMLDecodeError:
        raise RuntimeError("TqSdk credential file is unavailable or invalid") from None


@dataclass(frozen=True, slots=True)
class TqQuoteFact:
    requested_symbol: str
    actual_contract: str
    variety: str
    source_time: datetime
    acquired_at: datetime
    last_price: Decimal
    bid_price: Decimal
    ask_price: Decimal
    bid_size: Decimal
    ask_size: Decimal
    source_ref: str = "tqsdk:quote:v1"
    lower_limit: Decimal | None = None
    upper_limit: Decimal | None = None
    price_tick: Decimal | None = None
    trading_time: Mapping[str, tuple[tuple[str, str], ...]] | None = None

    def to_dict(self) -> dict[str, JsonValue]:
        payload: dict[str, JsonValue] = {
            "requested_symbol": self.requested_symbol,
            "actual_contract": self.actual_contract,
            "variety": self.variety,
            "source_time": self.source_time.isoformat(),
            "acquired_at": self.acquired_at.isoformat(),
            "last_price": str(self.last_price),
            "bid_price": str(self.bid_price),
            "ask_price": str(self.ask_price),
            "bid_size": str(self.bid_size),
            "ask_size": str(self.ask_size),
            "source_ref": self.source_ref,
        }
        if self.lower_limit is not None or self.upper_limit is not None or self.price_tick is not None:
            payload.update(
                lower_limit=str(self.lower_limit), upper_limit=str(self.upper_limit), price_tick=str(self.price_tick)
            )
        if self.trading_time is not None:
            payload["trading_time"] = {name: tuple(periods) for name, periods in self.trading_time.items()}
        return payload


@dataclass(frozen=True, slots=True)
class TqObservedSymbol:
    requested_symbol: str
    actual_contract: str
    sample_count: int
    first_source_time: datetime
    last_source_time: datetime
    source_ref: str = "tqsdk:quote:v1"

    def to_dict(self) -> dict[str, str | int]:
        return {
            "requested_symbol": self.requested_symbol,
            "actual_contract": self.actual_contract,
            "sample_count": self.sample_count,
            "first_source_time": self.first_source_time.isoformat(),
            "last_source_time": self.last_source_time.isoformat(),
            "source_ref": self.source_ref,
        }


@dataclass(frozen=True, slots=True)
class TqObservationResult:
    symbols: tuple[TqObservedSymbol, ...]
    accepted_updates: int
    quality_status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "status": "READ_ONLY_OBSERVATION_COMPLETED",
            "quality_status": self.quality_status,
            "execution_authority": False,
            "decision_eligible": False,
            "accepted_updates": self.accepted_updates,
            "symbols": [item.to_dict() for item in self.symbols],
        }


def _identity(symbol: str) -> tuple[Exchange, str, bool]:
    if not isinstance(symbol, str) or symbol != symbol.strip():
        raise TqQuoteError("symbol must be exact source text")
    main = _MAIN.fullmatch(symbol)
    contract = _CONTRACT.fullmatch(symbol)
    if main is None and contract is None:
        raise TqQuoteError("symbol must be a TqSdk main or listed futures contract")
    match = main or contract
    assert match is not None
    try:
        exchange = Exchange(match.group(1))
    except ValueError as error:
        raise TqQuoteError("exchange is not yet supported by the instrument registry") from error
    variety = match.group(2).upper()
    if contract is not None and len(contract.group(3)) != _DELIVERY_LENGTH[exchange]:
        raise TqQuoteError("contract delivery code length differs from exchange rule")
    return exchange, variety, main is not None


def _decimal(value: object, name: str, *, positive: bool) -> Decimal:
    if value is None or isinstance(value, bool):
        raise TqQuoteError(f"{name} is missing")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise TqQuoteError(f"{name} is not numeric") from error
    if not number.is_finite() or number < 0 or (positive and number == 0):
        raise TqQuoteError(f"{name} is not finite and valid")
    return number


def normalize_tq_quote(
    requested_symbol: str,
    raw: Mapping[str, object],
    *,
    acquired_at: datetime,
    max_age_seconds: int = 120,
    require_daily_limits: bool = False,
) -> TqQuoteFact:
    """Bind one source quote to an actual contract and explicit Shanghai time."""

    exchange, variety, is_main = _identity(requested_symbol)
    if acquired_at.tzinfo is None or acquired_at.utcoffset() is None or max_age_seconds < 1:
        raise TqQuoteError("acquisition time and freshness policy must be explicit")
    actual = raw.get("underlying_symbol") if is_main else requested_symbol
    if not isinstance(actual, str):
        raise TqQuoteError("main quote has no actual underlying contract")
    actual_exchange, actual_variety, actual_is_main = _identity(actual)
    if actual_is_main or actual_exchange is not exchange or actual_variety != variety:
        raise TqQuoteError("underlying contract does not match requested variety")
    source_text = raw.get("datetime")
    if not isinstance(source_text, str) or not source_text.strip():
        raise TqQuoteError("source timestamp is absent")
    try:
        source_time = datetime.fromisoformat(source_text)
    except ValueError as error:
        raise TqQuoteError("source timestamp is malformed") from error
    if source_time.tzinfo is None:
        source_time = source_time.replace(tzinfo=_SHANGHAI)
    elif source_time.utcoffset() != _SHANGHAI.utcoffset(source_time):
        raise TqQuoteError("source timestamp is not Asia/Shanghai")
    source_time = source_time.astimezone(UTC)
    acquired = acquired_at.astimezone(UTC)
    age = (acquired - source_time).total_seconds()
    if age < 0:
        raise TqFutureQuoteError(source_time, acquired)
    if age > max_age_seconds:
        raise TqQuoteError("quote is future-dated or stale")
    last = _decimal(raw.get("last_price"), "last_price", positive=True)
    bid = _decimal(raw.get("bid_price1"), "bid_price1", positive=True)
    ask = _decimal(raw.get("ask_price1"), "ask_price1", positive=True)
    bid_size = _decimal(raw.get("bid_volume1"), "bid_volume1", positive=True)
    ask_size = _decimal(raw.get("ask_volume1"), "ask_volume1", positive=True)
    if bid > ask:
        raise TqQuoteError("quote has a crossed top of book")
    bounds = (raw.get("lower_limit"), raw.get("upper_limit"), raw.get("price_tick"))
    parsed_bounds: tuple[Decimal | None, Decimal | None, Decimal | None] = (None, None, None)
    if require_daily_limits:
        if any(value is None for value in bounds):
            raise TqQuoteError("same-batch quote limit metadata is incomplete")
        lower, upper, tick = (
            _decimal(bounds[0], "lower_limit", positive=True),
            _decimal(bounds[1], "upper_limit", positive=True),
            _decimal(bounds[2], "price_tick", positive=True),
        )
        if lower >= upper or lower % tick != 0 or upper % tick != 0:
            raise TqQuoteError("same-batch quote limits conflict with tick")
        parsed_bounds = lower, upper, tick
    return TqQuoteFact(
        requested_symbol,
        actual,
        variety,
        source_time,
        acquired,
        last,
        bid,
        ask,
        bid_size,
        ask_size,
        lower_limit=parsed_bounds[0],
        upper_limit=parsed_bounds[1],
        price_tick=parsed_bounds[2],
        trading_time=_trading_time_payload(raw.get("trading_time")),
    )


class _QuoteRef(Protocol):
    datetime: str
    underlying_symbol: str
    last_price: object
    bid_price1: object
    ask_price1: object
    bid_volume1: object
    ask_volume1: object
    lower_limit: object
    upper_limit: object
    price_tick: object


class _QuoteApi(Protocol):
    def get_quote(self, symbol: str) -> _QuoteRef: ...
    def wait_update(self, deadline: float) -> bool: ...
    def close(self) -> None: ...


def _sdk_api(account: str, password: str) -> _QuoteApi:
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            from tqsdk import TqApi, TqAuth  # type: ignore

            return TqApi(auth=TqAuth(account, password))
    except ImportError as error:
        raise RuntimeError("TqSdk optional dependency is not installed") from error


def _quote_payload(ref: _QuoteRef, *, include_daily_limits: bool = False) -> dict[str, object]:
    payload = {
        "datetime": ref.datetime,
        "underlying_symbol": ref.underlying_symbol,
        "last_price": ref.last_price,
        "bid_price1": ref.bid_price1,
        "ask_price1": ref.ask_price1,
        "bid_volume1": ref.bid_volume1,
        "ask_volume1": ref.ask_volume1,
    }
    source_times = getattr(ref, "trading_time", None)
    if source_times is not None:
        payload["trading_time"] = {
            name: source_times.get(name) if isinstance(source_times, Mapping) else getattr(source_times, name, None)
            for name in ("day", "night")
        }
    if include_daily_limits:
        payload.update(
            lower_limit=getattr(ref, "lower_limit", None),
            upper_limit=getattr(ref, "upper_limit", None),
            price_tick=getattr(ref, "price_tick", None),
        )
    return payload


def _trading_time_payload(value: object) -> Mapping[str, tuple[tuple[str, str], ...]] | None:
    """Copy optional source metadata without guessing missing sessions."""
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {"day", "night"}:
        raise TqQuoteError("trading time requires day and night source periods")
    result = {}
    for name in ("day", "night"):
        periods = value[name]
        if not isinstance(periods, (tuple, list)) or len(periods) > 32:
            raise TqQuoteError("trading time source periods are malformed")
        copied = []
        for pair in periods:
            if not isinstance(pair, (tuple, list)) or len(pair) != 2 or any(not isinstance(item, str) for item in pair):
                raise TqQuoteError("trading time source interval is malformed")
            copied.append((pair[0], pair[1]))
        result[name] = tuple(copied)
    return result


def _credentials(account: str | None, password: str | None) -> tuple[str, str]:
    resolved_account = account or os.getenv("FAO_TQSDK_ACCOUNT")
    resolved_password = password or os.getenv("FAO_TQSDK_PASSWORD")
    if not resolved_account or not resolved_account.strip() or not resolved_password or not resolved_password.strip():
        raise RuntimeError("FAO_TQSDK_ACCOUNT and FAO_TQSDK_PASSWORD are required")
    return resolved_account, resolved_password


def read_tq_quotes(
    symbols: tuple[str, ...],
    *,
    timeout_seconds: int = 10,
    max_age_seconds: int = 120,
    account: str | None = None,
    password: str | None = None,
    api_factory: Callable[[str, str], _QuoteApi] = _sdk_api,
) -> tuple[TqQuoteFact, ...]:
    """One bounded, source-only subscription session with no fallback or order API."""

    if not symbols or len(symbols) != len(set(symbols)) or timeout_seconds < 1 or max_age_seconds < 1:
        raise TqQuoteError("probe requires unique symbols and a positive timeout")
    for symbol in symbols:
        _identity(symbol)
    account, password = _credentials(account, password)
    try:
        api = api_factory(account, password)
    except Exception:
        raise TqQuoteError("TqSdk initialization failed") from None
    try:
        references = {symbol: api.get_quote(symbol) for symbol in symbols}
        deadline = time.time() + timeout_seconds
        while any(
            not ref.datetime or (_MAIN.fullmatch(symbol) and not ref.underlying_symbol)
            for symbol, ref in references.items()
        ):
            if not api.wait_update(deadline=deadline):
                raise TqQuoteError("TqSdk quote subscription timed out")
        acquired_at = datetime.now(UTC)
        return tuple(
            normalize_tq_quote(
                symbol,
                _quote_payload(ref),
                acquired_at=acquired_at,
                max_age_seconds=max_age_seconds,
            )
            for symbol, ref in references.items()
        )
    except TqQuoteError:
        raise
    except Exception:
        raise TqQuoteError("TqSdk transport failed") from None
    finally:
        try:
            api.close()
        except Exception:
            raise TqQuoteError("TqSdk close failed") from None


def observe_tq_quotes(
    symbols: tuple[str, ...],
    *,
    duration_seconds: int = 5,
    max_updates: int = 100,
    max_age_seconds: int = 120,
    account: str | None = None,
    password: str | None = None,
    api_factory: Callable[[str, str], _QuoteApi] = _sdk_api,
) -> TqObservationResult:
    """Bounded source-only observation; never persists ticks or grants decision use."""

    if (
        not symbols
        or len(symbols) != len(set(symbols))
        or not 1 <= duration_seconds <= 300
        or not 1 <= max_updates <= 10000
        or max_age_seconds < 1
    ):
        raise TqQuoteError("observation requires unique symbols and bounded limits")
    for symbol in symbols:
        _identity(symbol)
    account, password = _credentials(account, password)
    try:
        api = api_factory(account, password)
    except Exception:
        raise TqQuoteError("TqSdk initialization failed") from None
    try:
        references = {symbol: api.get_quote(symbol) for symbol in symbols}
        deadline = time.monotonic() + duration_seconds
        first: dict[str, TqQuoteFact] = {}
        latest: dict[str, TqQuoteFact] = {}
        counts = {symbol: 0 for symbol in symbols}
        accepted_updates = 0
        while True:
            acquired_at = datetime.now(UTC)
            for symbol, ref in references.items():
                if not ref.datetime or (_MAIN.fullmatch(symbol) and not ref.underlying_symbol):
                    continue
                fact = normalize_tq_quote(
                    symbol, _quote_payload(ref), acquired_at=acquired_at, max_age_seconds=max_age_seconds
                )
                previous = latest.get(symbol)
                if previous is not None:
                    if fact.actual_contract != previous.actual_contract:
                        raise TqQuoteError("actual contract changed during observation")
                    if fact.source_time < previous.source_time:
                        raise TqQuoteError("source timestamp moved backward")
                    if fact.source_time == previous.source_time:
                        if _quote_values(fact) != _quote_values(previous):
                            raise TqQuoteError("quote changed without a new source timestamp")
                        continue
                    accepted_updates += 1
                else:
                    first[symbol] = fact
                latest[symbol] = fact
                counts[symbol] += 1
            if len(latest) == len(symbols) and (accepted_updates >= max_updates or time.monotonic() >= deadline):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not api.wait_update(deadline=time.time() + remaining):
                if len(latest) != len(symbols):
                    raise TqQuoteError("TqSdk quote subscription timed out")
                break
        checked_at = datetime.now(UTC)
        for symbol, ref in references.items():
            normalize_tq_quote(symbol, _quote_payload(ref), acquired_at=checked_at, max_age_seconds=max_age_seconds)
        return TqObservationResult(
            tuple(
                TqObservedSymbol(
                    symbol,
                    latest[symbol].actual_contract,
                    counts[symbol],
                    first[symbol].source_time,
                    latest[symbol].source_time,
                )
                for symbol in symbols
            ),
            accepted_updates,
            "SOURCE_UPDATES_OBSERVED" if all(counts[symbol] > 1 for symbol in symbols) else "SOURCE_UPDATES_PARTIAL",
        )
    except TqQuoteError:
        raise
    except Exception:
        raise TqQuoteError("TqSdk transport failed") from None
    finally:
        try:
            api.close()
        except Exception:
            raise TqQuoteError("TqSdk close failed") from None


def _quote_values(fact: TqQuoteFact) -> tuple[Decimal, ...]:
    return (
        fact.last_price,
        fact.bid_price,
        fact.ask_price,
        fact.bid_size,
        fact.ask_size,
        *(value for value in (fact.lower_limit, fact.upper_limit, fact.price_tick) if value is not None),
    )
