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


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_MAIN = re.compile(r"^KQ\.m@([A-Z]+)\.([A-Za-z]{1,3})$")
_CONTRACT = re.compile(r"^([A-Z]+)\.([A-Za-z]{1,3})([0-9]{3,4})$")
_DELIVERY_LENGTH = {Exchange.CZCE: 3, Exchange.SHFE: 4, Exchange.DCE: 4, Exchange.CFFEX: 4, Exchange.INE: 4}


class TqQuoteError(ValueError):
    """A source fact cannot be safely admitted even for a read-only probe."""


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

    def to_dict(self) -> dict[str, str]:
        return {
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
    if age < 0 or age > max_age_seconds:
        raise TqQuoteError("quote is future-dated or stale")
    last = _decimal(raw.get("last_price"), "last_price", positive=True)
    bid = _decimal(raw.get("bid_price1"), "bid_price1", positive=True)
    ask = _decimal(raw.get("ask_price1"), "ask_price1", positive=True)
    bid_size = _decimal(raw.get("bid_volume1"), "bid_volume1", positive=True)
    ask_size = _decimal(raw.get("ask_volume1"), "ask_volume1", positive=True)
    if bid > ask:
        raise TqQuoteError("quote has a crossed top of book")
    return TqQuoteFact(requested_symbol, actual, variety, source_time, acquired, last, bid, ask, bid_size, ask_size)


class _QuoteRef(Protocol):
    datetime: str
    underlying_symbol: str
    last_price: object
    bid_price1: object
    ask_price1: object
    bid_volume1: object
    ask_volume1: object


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
    account = account or os.getenv("FAO_TQSDK_ACCOUNT")
    password = password or os.getenv("FAO_TQSDK_PASSWORD")
    if not account or not account.strip() or not password or not password.strip():
        raise RuntimeError("FAO_TQSDK_ACCOUNT and FAO_TQSDK_PASSWORD are required")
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
                {
                    "datetime": ref.datetime,
                    "underlying_symbol": ref.underlying_symbol,
                    "last_price": ref.last_price,
                    "bid_price1": ref.bid_price1,
                    "ask_price1": ref.ask_price1,
                    "bid_volume1": ref.bid_volume1,
                    "ask_volume1": ref.ask_volume1,
                },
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
