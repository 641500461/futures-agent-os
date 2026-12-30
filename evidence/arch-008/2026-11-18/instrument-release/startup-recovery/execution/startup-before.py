"""Configured direct-contract identity startup; cached identity is never an execution quote."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from pathlib import Path
from typing import Callable, Any, Mapping, Protocol, TypedDict, cast
from zoneinfo import ZoneInfo

from futures_agent_os.reference_market_data.instrument_registry import (
    AliasMapping,
    EffectiveInterval,
    Exchange,
    Instrument,
    InstrumentRegistry,
    ReferenceProvenance,
    Variety,
    registry_content_sha256,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt

from .tqsdk_quotes import TqQuoteError, _sdk_api, _identity


def _contract(symbol: str) -> tuple[Exchange, str, str]:
    exchange, code, main = _identity(symbol)
    if main:
        raise ValueError("startup requires a configured direct contract")
    return exchange, code, symbol.split(".", 1)[1][len(code) :]


def _delivery_matches(row: Mapping[str, Any], delivery: str) -> bool:
    year, month = row.get("delivery_year"), row.get("delivery_month")
    return (
        type(year) is int
        and type(month) is int
        and 1 <= month <= 12
        and f"{year:04d}{month:02d}"[-len(delivery) :] == delivery
    )


def configured_symbols(runtime: Path) -> tuple[str, ...]:
    release = json.loads((runtime / "rules.json").read_text())
    symbols = tuple(dict.fromkeys(rule["actual_contract"] for rule in release["rules"]))
    if not symbols:
        raise ValueError("startup requires configured contracts")
    for symbol in symbols:
        _contract(symbol)
    return symbols


class IdentityQueryTimeout(TqQuoteError):
    """Only a bounded instrument catalog timeout permits the reviewed cache."""


class _InfoTable(Protocol):
    def to_dict(self, orient: str) -> list[dict[str, Any]]: ...


class _InfoApi(Protocol):
    def query_symbol_info(self, symbol: str) -> _InfoTable: ...
    def close(self) -> None: ...


class PilotCatalogIdentity(TypedDict):
    """Only the fixed contract fields returned by the catalog; values still require validation."""

    instrument_id: object
    exchange_id: object
    product_id: object
    ins_class: object
    expired: object
    delivery_year: object
    delivery_month: object
    expire_datetime: object
    price_tick: object
    volume_multiple: object
    min_limit_order_volume: object


def read_pilot_identity(
    symbol: str,
    *,
    account: str,
    password: str,
    api_factory: Callable[[str, str], object] = _sdk_api,
) -> PilotCatalogIdentity:
    """Query the SDK instrument catalog (30s SDK deadline), never the execution quote feed."""
    _contract(symbol)
    try:
        api = cast(_InfoApi, api_factory(account, password))
    except Exception:
        raise TqQuoteError("pilot identity source initialization failed") from None
    try:
        try:
            records = api.query_symbol_info(symbol).to_dict("records")
        except Exception as error:
            from tqsdk.exceptions import TqTimeoutError  # type: ignore[import-untyped]

            if isinstance(error, TqTimeoutError):
                raise IdentityQueryTimeout("pilot identity catalog timed out") from None
            raise TqQuoteError("pilot identity catalog read failed") from None
        if len(records) != 1:
            raise ValueError("pilot identity catalog requires one record")
        return cast(PilotCatalogIdentity, {key: records[0].get(key) for key in PilotCatalogIdentity.__required_keys__})
    finally:
        try:
            api.close()
        except Exception:
            raise TqQuoteError("pilot identity source close failed") from None


def _approved_rule(runtime: Path, symbol: str) -> dict[str, Any]:
    raw = (runtime / "rules.json").read_bytes()
    release = json.loads(raw)
    version = release.get("release_version")
    if release.get("schema_version") != "tqsdk-contract-rule-release-v1" or type(version) is not int or version < 1:
        raise ValueError("pilot identity rule release differs")
    matching = [rule for rule in release["rules"] if rule["actual_contract"] == symbol]
    if len(matching) != 1:
        raise ValueError("pilot approved rule unavailable")
    return cast(dict[str, Any], matching[0])


def _static_aliases(
    runtime: Path, symbol: str, row: Mapping[str, Any], now: datetime
) -> tuple[tuple[AliasMapping, ...], dict[str, Any]]:
    exchange, code, delivery = _contract(symbol)
    if (
        row.get("instrument_id") != symbol
        or row.get("exchange_id") != exchange.value
        or str(row.get("product_id")).upper() != code
        or row.get("ins_class") != "FUTURE"
        or row.get("expired") is not False
        or isinstance(row.get("delivery_month"), bool)
        or not _delivery_matches(row, delivery)
    ):
        raise ValueError("pilot static catalog exact listed contract differs")
    raw_expiry = row.get("expire_datetime")
    if isinstance(raw_expiry, bool) or not isinstance(raw_expiry, (int, float)) or not math.isfinite(raw_expiry):
        raise ValueError("pilot static catalog expiry unavailable")
    try:
        expiry = datetime.fromtimestamp(raw_expiry, UTC)
    except OverflowError, OSError, ValueError:
        raise ValueError("pilot static catalog expiry unavailable") from None
    rule = _approved_rule(runtime, symbol)
    if expiry <= now or expiry.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() != rule["last_trading_date"]:
        raise ValueError("pilot static catalog expiry differs from active contract")
    if datetime.fromisoformat(rule["provenance"]["acquired_at"]) > now:
        raise ValueError("pilot identity rule is not yet visible")
    economics = {}
    for field, rule_field in (
        ("price_tick", "tick_size"),
        ("volume_multiple", "multiplier"),
        ("min_limit_order_volume", "minimum_order_quantity"),
    ):
        try:
            value = Decimal(str(row.get(field)))
        except InvalidOperation:
            raise ValueError("pilot static catalog economics unavailable") from None
        if not value.is_finite() or value <= 0 or value != Decimal(rule[rule_field]["amount"]):
            raise ValueError("pilot static catalog economics differ from approved rule")
        economics[field] = str(value)
    evidence = {
        "symbol": symbol,
        "source_ref": "tqsdk:query_symbol_info",
        "kind": "SOURCE_STATIC_IDENTITY_ONLY",
        "acquired_at": now.isoformat(),
        "source_published_at": None,
        "identity_valid_until": expiry.isoformat(),
        **economics,
        "execution_quote": False,
        "execution_authority": False,
        "daily_limits_restored": False,
    }
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    start = RecordedAt.from_datetime(now)
    provenance = ReferenceProvenance(f"tqsdk:query_symbol_info:{symbol}", start, source_revision=digest)
    interval = EffectiveInterval(start, RecordedAt.from_datetime(expiry))
    variety = Variety(exchange, code, f"{exchange.value}.{code}")
    return tuple(
        AliasMapping(target.reference_id, target, interval, 1, provenance)
        for target in (variety, Instrument(variety, delivery))
    ), evidence


def _cached_aliases(
    runtime: Path, symbol: str, *, now: datetime, symbols: tuple[str, ...]
) -> tuple[tuple[AliasMapping, ...], dict[str, Any]]:
    exchange, code, delivery = _contract(symbol)
    cache_path = runtime / "live-metadata.json"
    raw_bytes = cache_path.read_bytes()
    cache = json.loads(raw_bytes)
    if not isinstance(cache, dict) or not set(symbols) <= set(cache):
        raise ValueError("pilot cached identity schema differs")
    raw = cache[symbol]
    if not isinstance(raw, dict) or raw.get("instrument_id") != symbol:
        raise ValueError("pilot cached identity exact contract differs")
    rule = _approved_rule(runtime, symbol)
    source = datetime.fromisoformat(raw["datetime"])
    if source.tzinfo is None:
        source = source.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    if source.utcoffset() != ZoneInfo("Asia/Shanghai").utcoffset(source):
        raise ValueError("pilot cached identity source timezone differs")
    source = source.astimezone(UTC)
    age = (now - source).total_seconds()
    expiry = datetime.fromtimestamp(float(raw["expire_datetime"]), UTC)
    reviewed = datetime.fromisoformat(rule["provenance"]["acquired_at"])
    if (
        not 0 <= age <= 86400
        or not source <= reviewed <= now
        or expiry <= now
        or expiry.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() != rule["last_trading_date"]
    ):
        raise ValueError("pilot cached identity stale, future or expired")
    if not _delivery_matches(raw, delivery):
        raise ValueError("pilot cached identity delivery differs")
    for field, rule_field in (
        ("price_tick", "tick_size"),
        ("volume_multiple", "multiplier"),
        ("min_limit_order_volume", "minimum_order_quantity"),
    ):
        value = Decimal(str(raw[field]))
        if not value.is_finite() or value <= 0 or value != Decimal(rule[rule_field]["amount"]):
            raise ValueError("pilot cached identity economics differ from approved rule")
    # Validate source bounds as historical metadata only; never install them as
    # today's daily limits. Existing rule/daily-quote owners remain authoritative.
    lower, upper, tick = (Decimal(str(raw[key])) for key in ("lower_limit", "upper_limit", "price_tick"))
    if not lower.is_finite() or not upper.is_finite() or not 0 < lower < upper or lower % tick or upper % tick:
        raise ValueError("pilot cached identity historical bounds differ")
    if lower != Decimal(rule["price_limits"]["lower"]["amount"]) or upper != Decimal(
        rule["price_limits"]["upper"]["amount"]
    ):
        raise ValueError("pilot cached identity historical bounds differ from approved rule")
    variety = Variety(exchange, code, f"{exchange.value}.{code}")
    instrument = Instrument(variety, delivery)
    file_hash = hashlib.sha256(raw_bytes).hexdigest()
    read_time = RecordedAt.from_datetime(now)
    provenance = ReferenceProvenance(
        source_ref=f"local-cache:maint003:identity-only:{symbol}:{cache_path.resolve()}",
        acquired_at=read_time,
        source_published_at=RecordedAt.from_datetime(source),
        source_revision=f"sha256:{file_hash};reviewed-source:{rule['provenance']['source_ref']}",
    )
    interval = EffectiveInterval(read_time, RecordedAt.from_datetime(expiry))
    aliases = tuple(
        AliasMapping(target.reference_id, target, interval, 1, provenance) for target in (variety, instrument)
    )
    return aliases, {
        "symbol": symbol,
        "kind": "CACHED_IDENTITY_ONLY",
        "cache_path": str(cache_path.resolve()),
        "cache_sha256": file_hash,
        "cache_read_at": now.isoformat(),
        "original_source_at": source.isoformat(),
        "source_age_seconds": age,
        "identity_valid_until": expiry.isoformat(),
        "execution_quote": False,
        "execution_authority": False,
        "daily_limits_restored": False,
    }


def pilot_startup_registry(
    runtime: Path,
    *,
    read_identity: Callable[[str], Mapping[str, Any]],
    symbols: tuple[str, ...] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[InstrumentRegistry, list[dict[str, Any]]]:
    """Direct instrument catalog first; no quote is needed to identify a fixed contract."""
    aliases: list[AliasMapping] = []
    observations: list[dict[str, Any]] = []
    symbols = configured_symbols(runtime) if symbols is None else symbols
    if not symbols or len({symbol.upper() for symbol in symbols}) != len(symbols):
        raise ValueError("startup requires unique configured contracts")
    for symbol in symbols:
        _contract(symbol)
        try:
            row = read_identity(symbol)
        except IdentityQueryTimeout:
            batch, observation = _cached_aliases(runtime, symbol, now=clock(), symbols=symbols)
            observation["fresh_metadata_status"] = "CATALOG_TIMED_OUT"
        else:
            now = clock()
            if now.tzinfo is None or now.utcoffset() is None:
                raise ValueError("pilot startup requires aware read time")
            batch, observation = _static_aliases(runtime, symbol, row, now)
        known = {alias.alias for alias in aliases}
        aliases.extend(alias for alias in batch if alias.alias not in known)
        observations.append(observation)
    frozen = tuple(aliases)
    digest = registry_content_sha256(frozen)
    return InstrumentRegistry(EntityId.deterministic("instrument_registry", digest), 1, frozen, digest), observations
