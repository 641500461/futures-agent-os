"""Operator-reviewed economic release with no invented future price bounds."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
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
    SimulationOpenGrant,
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
    historical_policies: tuple[DynamicPriceLimitPolicy, ...] = ()
    future_policies: tuple[DynamicPriceLimitPolicy, ...] = ()
    simulation_open_grants: tuple[SimulationOpenGrant, ...] = ()

    def policy_for(self, date: TradingDate, as_of: RecordedAt) -> DynamicPriceLimitPolicy:
        matches = tuple(
            policy
            for policy in (self.policy, *self.historical_policies, *self.future_policies)
            if policy.covers(date, as_of)
        )
        if len(matches) != 1:
            raise ValueError("reviewed dynamic daily-limit policy unavailable")
        return matches[0]

    def rule_for(self, instrument: Instrument, date: TradingDate, as_of: RecordedAt) -> ReviewedEconomicRule:
        matches = tuple(rule for rule in self.rules if rule.instrument == instrument and rule.covers(date, as_of))
        if len(matches) != 1:
            raise ValueError("reviewed economics or dynamic daily-limit policy unavailable")
        self.policy_for(date, as_of)
        return matches[0]

    def open_grant_for(self, instrument: Instrument, as_of: RecordedAt) -> SimulationOpenGrant | None:
        matches = tuple(
            grant for grant in self.simulation_open_grants if grant.active_at(instrument.reference_id, as_of)
        )
        if len(matches) > 1:
            raise ValueError("overlapping local simulation OPEN grants")
        return matches[0] if matches else None


def load_tq_dynamic_rule_release(
    path: Path, *, instrument_registry: InstrumentRegistry, as_of: RecordedAt
) -> DynamicRuleRelease:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("dynamic Tq rule release is unreadable JSON") from error
    if not isinstance(payload, dict):
        raise ValueError("dynamic release must be an object")
    historical_raw = payload.get("historical_policies", [])
    future_raw = payload.get("future_policies", [])
    grants_raw = payload.get("simulation_open_grants", [])
    root = _object(
        payload,
        {"schema_version", "release_version", "policy", "economic_rules"}
        | ({"historical_policies"} if "historical_policies" in payload else set())
        | ({"future_policies"} if "future_policies" in payload else set())
        | ({"simulation_open_grants"} if "simulation_open_grants" in payload else set()),
        "dynamic release",
    )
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
    if not isinstance(historical_raw, list):
        raise ValueError("historical_policies must be a list")
    historical_policies = tuple(_policy(item, as_of) for item in historical_raw)
    if not isinstance(future_raw, list):
        raise ValueError("future_policies must be a list")
    future_policies = tuple(_policy(item, as_of) for item in future_raw)
    all_policies = (policy, *historical_policies, *future_policies)
    if len({item.content_sha256 for item in all_policies}) != len(all_policies):
        raise ValueError("dynamic policies contain duplicate authority")
    if any(item.protection_until.value < item.effective.effective_from.value for item in all_policies):
        raise ValueError("daily-limit policy has no covered trading date")
    if any(item.protection_until.value >= policy.effective.effective_from.value for item in historical_policies):
        raise ValueError("historical daily-limit policy overlaps current authority")
    if any(item.effective.effective_from.value <= policy.protection_until.value for item in future_policies):
        raise ValueError("future daily-limit policy overlaps current authority")
    ordered_policies = sorted(all_policies, key=lambda item: item.effective.effective_from.value)
    if any(
        earlier.protection_until.value >= later.effective.effective_from.value
        for earlier, later in zip(ordered_policies, ordered_policies[1:])
    ):
        raise ValueError("daily-limit policies overlap")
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
    if not isinstance(grants_raw, list):
        raise ValueError("simulation_open_grants must be a list")
    grants = tuple(_simulation_open_grant(item, as_of) for item in grants_raw)
    if len({grant.instrument for grant in grants}) != len(grants):
        raise ValueError("overlapping local simulation OPEN grants")
    by_contract = {rule.instrument.reference_id: rule.instrument for rule in rules}
    for grant in grants:
        instrument = by_contract.get(grant.instrument)
        if instrument is None:
            raise ValueError("local simulation OPEN grant lacks exact-contract economics")
        matching_rules = tuple(rule for rule in rules if rule.instrument == instrument)
        if not matching_rules or any(
            not rule.offset_rules.close_allowed
            or not rule.offset_rules.close_today_allowed
            or grant.max_per_proposal > Decimal(str(rule.limits.max_daily_open_quantity.amount))
            or grant.max_concurrent > Decimal(str(rule.limits.max_open_position.amount))
            for rule in matching_rules
        ):
            raise ValueError("local simulation OPEN grant differs from immutable dated authority")
    return DynamicRuleRelease(
        release_version,
        policy,
        rules,
        canonical_sha256(_immutable_json(root)),
        historical_policies,
        future_policies,
        grants,
    )


def _simulation_open_grant(value: object, as_of: RecordedAt) -> SimulationOpenGrant:
    raw = _object(
        value,
        {
            "grant_id",
            "version",
            "source_ref",
            "purpose",
            "actual_contract",
            "acquired_at",
            "max_per_proposal",
            "max_concurrent",
        },
        "simulation OPEN grant",
    )
    grant_id = _text(raw["grant_id"], "grant_id")
    source_ref = _text(raw["source_ref"], "grant source_ref")
    instrument = _text(raw["actual_contract"], "grant actual_contract")
    if (
        raw["purpose"] != "LOCAL_SIMULATION_ONLY"
        or not source_ref.startswith("operator-simulation:")
        or not re.fullmatch(r"SHFE\.[a-z]{2}\d{4}", instrument)
    ):
        raise ValueError("OPEN grant is restricted to exact local simulation authority")
    acquired = RecordedAt.parse(_text(raw["acquired_at"], "grant acquired_at"))
    if acquired.value > as_of.value:
        raise ValueError("OPEN grant is not yet visible")
    try:
        per_proposal = Decimal(_text(raw["max_per_proposal"], "grant max_per_proposal"))
        concurrent = Decimal(_text(raw["max_concurrent"], "grant max_concurrent"))
    except InvalidOperation as error:
        raise ValueError("OPEN grant quantity is invalid") from error
    if not all(item.is_finite() and item == Decimal(1) for item in (per_proposal, concurrent)):
        raise ValueError("OPEN grant must be limited to one lot per proposal and concurrently")
    return SimulationOpenGrant(
        grant_id,
        _positive_int(raw["version"], "grant version"),
        source_ref,
        instrument.upper(),
        acquired,
        per_proposal,
        concurrent,
        canonical_sha256(_immutable_json(raw)),
    )


def _policy(value: object, as_of: RecordedAt) -> DynamicPriceLimitPolicy:
    raw = _object(
        value,
        {"policy_id", "version", "effective", "protection_until", "provenance", "source_ref"},
        "historical daily limit policy",
    )
    policy = DynamicPriceLimitPolicy(
        _text(raw["policy_id"], "policy_id"),
        _positive_int(raw["version"], "policy version"),
        _interval(raw["effective"]),
        TradingDate.parse(_text(raw["protection_until"], "protection_until")),
        _provenance(raw["provenance"], as_of),
        _text(raw["source_ref"], "policy source_ref"),
        canonical_sha256(_immutable_json(raw)),
    )
    if policy.source_ref != "tqsdk:quote:v1":
        raise ValueError("historical daily limits require the reviewed Tq quote source")
    return policy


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
