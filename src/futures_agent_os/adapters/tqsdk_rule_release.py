"""Strict loader for operator-reviewed complete TqSdk contract-rule releases.

No economic field is defaulted or inferred from quote metadata.  Every rule
must bind an exact Instrument already visible in the InstrumentRegistry.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import time
import json
from pathlib import Path

from futures_agent_os.reference_market_data import (
    ContractFee,
    ContractRuleRegistry,
    ContractRuleVersion,
    DeliveryRestrictions,
    FeeBasis,
    FeeSchedule,
    Instrument,
    InstrumentRegistry,
    MarginRequirements,
    OffsetRules,
    PositionTradingLimits,
    PriceLimitRange,
    Rate,
    ReferenceProvenance,
    RuleEffectiveInterval,
    TradingSession,
    contract_rule_registry_content_sha256,
)
from futures_agent_os.shared_kernel import EntityId, Failure, Money, Price, Quantity, RecordedAt, TradingDate


TQ_RULE_RELEASE_SCHEMA = "tqsdk-contract-rule-release-v1"
_RULE_KEYS = frozenset(
    {
        "actual_contract",
        "version",
        "effective",
        "provenance",
        "multiplier",
        "tick_size",
        "minimum_order_quantity",
        "margin",
        "fees",
        "price_limits",
        "sessions",
        "last_trading_date",
        "delivery_restrictions",
        "limits",
        "offset_rules",
    }
)


def load_tq_contract_rule_registry(
    path: Path,
    *,
    instrument_registry: InstrumentRegistry,
    as_of: RecordedAt,
) -> ContractRuleRegistry:
    """Load a complete immutable rule release and bind every exact contract."""

    if not isinstance(path, Path):
        raise TypeError("rule release path must be a Path")
    if not isinstance(instrument_registry, InstrumentRegistry) or not isinstance(as_of, RecordedAt):
        raise TypeError("rule release requires InstrumentRegistry and RecordedAt")
    try:
        payload: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("TqSdk rule release is unreadable JSON") from error
    root = _object(payload, {"schema_version", "release_version", "rules"}, "rule release")
    if _text(root["schema_version"], "schema_version") != TQ_RULE_RELEASE_SCHEMA:
        raise ValueError("TqSdk rule release schema_version is unsupported")
    release_version = _positive_int(root["release_version"], "release_version")
    raw_rules = root["rules"]
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ValueError("TqSdk rule release requires a non-empty rules list")
    rules = tuple(_rule(item, instrument_registry=instrument_registry, as_of=as_of) for item in raw_rules)
    if len({rule.rule_id for rule in rules}) != len(rules):
        raise ValueError("TqSdk rule release repeats an immutable rule identity")
    by_instrument: dict[str, list[ContractRuleVersion]] = {}
    for rule in rules:
        by_instrument.setdefault(rule.instrument.reference_id, []).append(rule)
    for versions in by_instrument.values():
        ordered = sorted(versions, key=lambda rule: rule.effective.effective_from.value)
        for earlier, later in zip(ordered, ordered[1:]):
            end = earlier.effective.effective_until
            if end is None or end.value > later.effective.effective_from.value:
                raise ValueError("TqSdk rule release contains overlapping exact-contract dates")
    digest = contract_rule_registry_content_sha256(rules)
    return ContractRuleRegistry(
        EntityId.deterministic("contract_rule_registry", f"tqsdk:{release_version}:{digest}"),
        release_version,
        rules,
        digest,
    )


def single_rule_capture_map(registry: ContractRuleRegistry) -> dict[str, ContractRuleVersion]:
    """Legacy capture paths cannot collapse dated versions into one rule."""

    if not isinstance(registry, ContractRuleRegistry):
        raise TypeError("capture rule mapping requires ContractRuleRegistry")
    rules = {rule.instrument.reference_id: rule for rule in registry.rules}
    if len(rules) != len(registry.rules):
        raise ValueError("legacy capture requires one dated rule per exact contract")
    return rules


def _rule(
    value: object,
    *,
    instrument_registry: InstrumentRegistry,
    as_of: RecordedAt,
) -> ContractRuleVersion:
    raw = _object(value, _RULE_KEYS, "rule")
    actual_contract = _text(raw["actual_contract"], "actual_contract")
    outcome = instrument_registry.resolve(actual_contract, as_of)
    if isinstance(outcome, Failure) or not isinstance(outcome.target, Instrument):
        reason = outcome.reason_code.value if isinstance(outcome, Failure) else "NOT_EXACT_INSTRUMENT"
        raise ValueError(f"TqSdk rule actual contract is not a visible Instrument: {reason}")
    instrument = outcome.target
    version = _positive_int(raw["version"], "rule version")
    effective_raw = _object(raw["effective"], {"from", "until"}, "effective")
    effective_until = effective_raw["until"]
    effective = RuleEffectiveInterval(
        TradingDate.parse(_text(effective_raw["from"], "effective.from")),
        TradingDate.parse(_text(effective_until, "effective.until")) if effective_until is not None else None,
    )
    provenance_raw = _object(
        raw["provenance"],
        {"source_ref", "acquired_at", "source_published_at", "source_revision"},
        "provenance",
    )
    published = provenance_raw["source_published_at"]
    revision = provenance_raw["source_revision"]
    provenance = ReferenceProvenance(
        _text(provenance_raw["source_ref"], "provenance.source_ref"),
        RecordedAt.parse(_text(provenance_raw["acquired_at"], "provenance.acquired_at")),
        RecordedAt.parse(_text(published, "provenance.source_published_at")) if published is not None else None,
        _text(revision, "provenance.source_revision") if revision is not None else None,
    )
    if not provenance.is_visible_at(as_of):
        raise ValueError("TqSdk rule provenance is not visible at as_of")
    multiplier = _quantity(raw["multiplier"], "multiplier")
    tick_size = _price(raw["tick_size"], "tick_size")
    minimum = _quantity(raw["minimum_order_quantity"], "minimum_order_quantity")
    margin_raw = _object(raw["margin"], {"initial", "maintenance"}, "margin")
    margin = MarginRequirements(
        _rate(margin_raw["initial"], "margin.initial"),
        _rate(margin_raw["maintenance"], "margin.maintenance"),
    )
    fees_raw = _object(raw["fees"], {"open", "close", "close_today"}, "fees")
    fees = FeeSchedule(
        _fee(fees_raw["open"], "fees.open"),
        _fee(fees_raw["close"], "fees.close"),
        _fee(fees_raw["close_today"], "fees.close_today"),
    )
    limits_raw = _object(raw["price_limits"], {"lower", "upper"}, "price_limits")
    price_limits = PriceLimitRange(
        _price(limits_raw["lower"], "price_limits.lower"),
        _price(limits_raw["upper"], "price_limits.upper"),
    )
    sessions_raw = raw["sessions"]
    if not isinstance(sessions_raw, list) or not sessions_raw:
        raise ValueError("sessions must be a non-empty list")
    sessions = tuple(_session(item) for item in sessions_raw)
    delivery_raw = _object(
        raw["delivery_restrictions"],
        {"new_open_forbidden_from", "close_only_from"},
        "delivery_restrictions",
    )
    delivery = DeliveryRestrictions(
        TradingDate.parse(_text(delivery_raw["new_open_forbidden_from"], "new_open_forbidden_from")),
        TradingDate.parse(_text(delivery_raw["close_only_from"], "close_only_from")),
    )
    trading_limits_raw = _object(
        raw["limits"],
        {"max_open_position", "max_daily_open_quantity", "max_daily_close_quantity"},
        "limits",
    )
    trading_limits = PositionTradingLimits(
        _quantity(trading_limits_raw["max_open_position"], "limits.max_open_position"),
        _quantity(trading_limits_raw["max_daily_open_quantity"], "limits.max_daily_open_quantity"),
        _quantity(trading_limits_raw["max_daily_close_quantity"], "limits.max_daily_close_quantity"),
    )
    offsets_raw = _object(raw["offset_rules"], {"open_allowed", "close_allowed", "close_today_allowed"}, "offset_rules")
    offsets = OffsetRules(
        _bool(offsets_raw["open_allowed"], "offset_rules.open_allowed"),
        _bool(offsets_raw["close_allowed"], "offset_rules.close_allowed"),
        _bool(offsets_raw["close_today_allowed"], "offset_rules.close_today_allowed"),
    )
    rule_identity = (
        f"{instrument.reference_id}:{version}:{provenance.source_ref}:"
        f"{provenance.source_revision or provenance.acquired_at.to_dict()['recorded_at']}"
    )
    return ContractRuleVersion(
        EntityId.deterministic("contract_rule", rule_identity),
        instrument,
        effective,
        version,
        provenance,
        multiplier,
        tick_size,
        minimum,
        margin,
        fees,
        price_limits,
        sessions,
        TradingDate.parse(_text(raw["last_trading_date"], "last_trading_date")),
        delivery,
        trading_limits,
        offsets,
    )


def _object(value: object, keys: set[str] | frozenset[str], label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{label} must be an object")
    if set(value) != set(keys):
        raise ValueError(f"{label} fields are incomplete or unexpected")
    return value


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{label} must be canonical text")
    return value


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _scale(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 18:
        raise ValueError(f"{label} must be an integer from 0 through 18")
    return value


def _decimal_input(value: object, label: str) -> str | int:
    if isinstance(value, bool) or isinstance(value, float) or not isinstance(value, (str, int)):
        raise ValueError(f"{label} must be an exact decimal string or integer")
    return value


def _bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be bool")
    return value


def _quantity(value: object, label: str) -> Quantity:
    raw = _object(value, {"amount", "unit", "scale"}, label)
    return Quantity(
        _decimal_input(raw["amount"], f"{label}.amount"),
        _text(raw["unit"], f"{label}.unit"),
        _scale(raw["scale"], f"{label}.scale"),
    )


def _price(value: object, label: str) -> Price:
    raw = _object(value, {"amount", "currency", "unit", "scale"}, label)
    return Price(
        _decimal_input(raw["amount"], f"{label}.amount"),
        _text(raw["currency"], f"{label}.currency"),
        _text(raw["unit"], f"{label}.unit"),
        _scale(raw["scale"], f"{label}.scale"),
    )


def _money(value: object, label: str) -> Money:
    raw = _object(value, {"amount", "currency", "scale"}, label)
    return Money(
        _decimal_input(raw["amount"], f"{label}.amount"),
        _text(raw["currency"], f"{label}.currency"),
        _scale(raw["scale"], f"{label}.scale"),
    )


def _rate(value: object, label: str) -> Rate:
    raw = _object(value, {"value", "scale"}, label)
    return Rate(_decimal_input(raw["value"], f"{label}.value"), _scale(raw["scale"], f"{label}.scale"))


def _fee(value: object, label: str) -> ContractFee:
    raw = _object(value, {"basis", "per_lot", "notional_rate"}, label)
    try:
        basis = FeeBasis(_text(raw["basis"], f"{label}.basis"))
    except ValueError as error:
        raise ValueError(f"{label}.basis is unsupported") from error
    if basis is FeeBasis.PER_LOT:
        if raw["per_lot"] is None or raw["notional_rate"] is not None:
            raise ValueError(f"{label} per-lot fee requires only per_lot")
        return ContractFee(basis, per_lot=_money(raw["per_lot"], f"{label}.per_lot"))
    if raw["notional_rate"] is None or raw["per_lot"] is not None:
        raise ValueError(f"{label} notional fee requires only notional_rate")
    return ContractFee(basis, notional_rate=_rate(raw["notional_rate"], f"{label}.notional_rate"))


def _session(value: object) -> TradingSession:
    raw = _object(value, {"name", "opens_at", "closes_at"}, "session")
    try:
        opens_at = time.fromisoformat(_text(raw["opens_at"], "session.opens_at"))
        closes_at = time.fromisoformat(_text(raw["closes_at"], "session.closes_at"))
    except ValueError as error:
        raise ValueError("session times must be ISO local clock values") from error
    return TradingSession(_text(raw["name"], "session.name"), opens_at, closes_at)


__all__ = ["TQ_RULE_RELEASE_SCHEMA", "load_tq_contract_rule_registry"]
