"""Operator-reviewed economic release with no invented future price bounds."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import cast

from futures_agent_os.reference_market_data import (
    DeliveryRestrictions,
    FeeSchedule,
    Instrument,
    InstrumentRegistry,
    MarginRequirements,
    OffsetRules,
    PositionTradingLimits,
    ReferenceProvenance,
    RuleEffectiveInterval,
)
from futures_agent_os.reference_market_data.dynamic_price_limits import (
    DynamicPriceLimitPolicy,
    ReviewedEconomicRule,
)
from futures_agent_os.shared_kernel import Failure, RecordedAt, TradingDate, canonical_sha256
from futures_agent_os.shared_kernel.observability import JsonValue

from .tqsdk_rule_release import (
    _RULE_KEYS,
    _bool,
    _fee,
    _object,
    _positive_int,
    _price,
    _quantity,
    _rate,
    _session,
    _text,
)


TQ_DYNAMIC_RULE_RELEASE_SCHEMA = "tqsdk-economic-daily-limit-release-v1"
_ECONOMIC_KEYS = _RULE_KEYS - {"price_limits"}


@dataclass(frozen=True, slots=True)
class DynamicRuleRelease:
    release_version: int
    policy: DynamicPriceLimitPolicy
    rules: tuple[ReviewedEconomicRule, ...]
    expected_content_sha256: str

    def rule_for(self, instrument: Instrument, date: TradingDate, as_of: RecordedAt) -> ReviewedEconomicRule:
        matches = tuple(rule for rule in self.rules if rule.instrument == instrument and rule.covers(date, as_of))
        if len(matches) != 1 or not self.policy.covers(date, as_of):
            raise ValueError("reviewed economics or dynamic daily-limit policy unavailable")
        return matches[0]


def load_tq_dynamic_rule_release(
    path: Path, *, instrument_registry: InstrumentRegistry, as_of: RecordedAt
) -> DynamicRuleRelease:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("dynamic Tq rule release is unreadable JSON") from error
    root = _object(payload, {"schema_version", "release_version", "policy", "economic_rules"}, "dynamic release")
    if root["schema_version"] != TQ_DYNAMIC_RULE_RELEASE_SCHEMA:
        raise ValueError("dynamic Tq rule release schema is unsupported")
    release_version = _positive_int(root["release_version"], "release_version")
    policy_raw = _object(
        root["policy"],
        {"policy_id", "version", "effective", "protection_until", "provenance", "source_ref"},
        "daily limit policy",
    )
    policy = DynamicPriceLimitPolicy(
        _text(policy_raw["policy_id"], "policy_id"),
        _positive_int(policy_raw["version"], "policy version"),
        _interval(policy_raw["effective"]),
        TradingDate.parse(_text(policy_raw["protection_until"], "protection_until")),
        _provenance(policy_raw["provenance"], as_of),
        _text(policy_raw["source_ref"], "policy source_ref"),
        canonical_sha256(_immutable_json(policy_raw)),
    )
    if policy.source_ref != "tqsdk:quote:v1":
        raise ValueError("dynamic daily limits require the reviewed Tq quote source")
    raw_rules = root["economic_rules"]
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ValueError("dynamic release requires economic_rules")
    rules = tuple(_economic_rule(item, instrument_registry=instrument_registry, as_of=as_of) for item in raw_rules)
    for left_index, left in enumerate(rules):
        for right in rules[left_index + 1 :]:
            if left.instrument != right.instrument:
                continue
            a, b = sorted((left, right), key=lambda rule: rule.effective.effective_from.value)
            if (
                a.effective.effective_until is None
                or a.effective.effective_until.value > b.effective.effective_from.value
            ):
                raise ValueError("reviewed economics have overlapping exact-contract dates")
    return DynamicRuleRelease(release_version, policy, rules, canonical_sha256(_immutable_json(root)))


def _economic_rule(
    value: object, *, instrument_registry: InstrumentRegistry, as_of: RecordedAt
) -> ReviewedEconomicRule:
    raw = _object(value, _ECONOMIC_KEYS, "economic rule")
    actual = _text(raw["actual_contract"], "actual_contract")
    outcome = instrument_registry.resolve(actual, as_of)
    if isinstance(outcome, Failure) or not isinstance(outcome.target, Instrument):
        raise ValueError("economic rule does not bind a visible exact contract")
    margin_raw = _object(raw["margin"], {"initial", "maintenance"}, "margin")
    fees_raw = _object(raw["fees"], {"open", "close", "close_today"}, "fees")
    delivery_raw = _object(
        raw["delivery_restrictions"], {"new_open_forbidden_from", "close_only_from"}, "delivery_restrictions"
    )
    trading_limits_raw = _object(
        raw["limits"], {"max_open_position", "max_daily_open_quantity", "max_daily_close_quantity"}, "limits"
    )
    offsets_raw = _object(raw["offset_rules"], {"open_allowed", "close_allowed", "close_today_allowed"}, "offset_rules")
    sessions_raw = raw["sessions"]
    if not isinstance(sessions_raw, list) or not sessions_raw:
        raise ValueError("economic rule requires sessions")
    return ReviewedEconomicRule(
        outcome.target,
        _positive_int(raw["version"], "economic version"),
        _interval(raw["effective"]),
        _provenance(raw["provenance"], as_of),
        _quantity(raw["multiplier"], "multiplier"),
        _price(raw["tick_size"], "tick_size"),
        _quantity(raw["minimum_order_quantity"], "minimum_order_quantity"),
        MarginRequirements(
            _rate(margin_raw["initial"], "margin.initial"), _rate(margin_raw["maintenance"], "margin.maintenance")
        ),
        FeeSchedule(
            _fee(fees_raw["open"], "fees.open"),
            _fee(fees_raw["close"], "fees.close"),
            _fee(fees_raw["close_today"], "fees.close_today"),
        ),
        tuple(_session(item) for item in sessions_raw),
        TradingDate.parse(_text(raw["last_trading_date"], "last_trading_date")),
        DeliveryRestrictions(
            TradingDate.parse(_text(delivery_raw["new_open_forbidden_from"], "new_open_forbidden_from")),
            TradingDate.parse(_text(delivery_raw["close_only_from"], "close_only_from")),
        ),
        PositionTradingLimits(
            _quantity(trading_limits_raw["max_open_position"], "limits.max_open_position"),
            _quantity(trading_limits_raw["max_daily_open_quantity"], "limits.max_daily_open_quantity"),
            _quantity(trading_limits_raw["max_daily_close_quantity"], "limits.max_daily_close_quantity"),
        ),
        OffsetRules(
            _bool(offsets_raw["open_allowed"], "offset_rules.open_allowed"),
            _bool(offsets_raw["close_allowed"], "offset_rules.close_allowed"),
            _bool(offsets_raw["close_today_allowed"], "offset_rules.close_today_allowed"),
        ),
        canonical_sha256(_immutable_json(raw)),
    )


def _immutable_json(value: object) -> JsonValue:
    if isinstance(value, list):
        return tuple(_immutable_json(item) for item in value)
    if isinstance(value, dict):
        return {str(key): _immutable_json(item) for key, item in value.items()}
    return cast(JsonValue, value)


def _interval(value: object) -> RuleEffectiveInterval:
    raw = _object(value, {"from", "until"}, "effective")
    until = raw["until"]
    return RuleEffectiveInterval(
        TradingDate.parse(_text(raw["from"], "effective.from")),
        TradingDate.parse(_text(until, "effective.until")) if until is not None else None,
    )


def _provenance(value: object, as_of: RecordedAt) -> ReferenceProvenance:
    raw = _object(value, {"source_ref", "acquired_at", "source_published_at", "source_revision"}, "provenance")
    published = raw["source_published_at"]
    revision = raw["source_revision"]
    result = ReferenceProvenance(
        _text(raw["source_ref"], "source_ref"),
        RecordedAt.parse(_text(raw["acquired_at"], "acquired_at")),
        RecordedAt.parse(_text(published, "source_published_at")) if published is not None else None,
        _text(revision, "source_revision") if revision is not None else None,
    )
    if not result.is_visible_at(as_of):
        raise ValueError("reviewed dynamic authority is not visible at as_of")
    return result
