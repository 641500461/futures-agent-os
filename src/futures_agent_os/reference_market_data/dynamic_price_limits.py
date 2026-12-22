"""Reviewed economics and same-batch quote limits for local simulation only."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import json

from futures_agent_os.shared_kernel import EntityId, Price, Quantity, RecordedAt, TradingDate, canonical_sha256

from .contract_rules import (
    ContractRuleRegistry,
    ContractRuleVersion,
    DeliveryRestrictions,
    FeeSchedule,
    MarginRequirements,
    OffsetRules,
    PositionTradingLimits,
    PriceLimitRange,
    RuleEffectiveInterval,
    TradingSession,
    contract_rule_registry_content_sha256,
)
from .instrument_registry import Instrument, ReferenceProvenance
from .data_lake import DatasetLayer, DatasetManifest, sha256_digest


@dataclass(frozen=True, slots=True)
class DynamicPriceLimitPolicy:
    policy_id: str
    version: int
    effective: RuleEffectiveInterval
    protection_until: TradingDate
    provenance: ReferenceProvenance
    source_ref: str
    content_sha256: str

    def covers(self, trading_date: TradingDate, as_of: RecordedAt) -> bool:
        return (
            self.effective.contains(trading_date)
            and trading_date.value <= self.protection_until.value
            and self.provenance.is_visible_at(as_of)
        )


@dataclass(frozen=True, slots=True)
class ReviewedEconomicRule:
    instrument: Instrument
    version: int
    effective: RuleEffectiveInterval
    provenance: ReferenceProvenance
    multiplier: Quantity
    tick_size: Price
    minimum_order_quantity: Quantity
    margin: MarginRequirements
    fees: FeeSchedule
    sessions: tuple[TradingSession, ...]
    last_trading_date: TradingDate
    delivery_restrictions: DeliveryRestrictions
    limits: PositionTradingLimits
    offset_rules: OffsetRules
    content_sha256: str

    def covers(self, trading_date: TradingDate, as_of: RecordedAt) -> bool:
        return self.effective.contains(trading_date) and self.provenance.is_visible_at(as_of)


@dataclass(frozen=True, slots=True)
class SimulationOpenGrant:
    """Persistent local permission layered over immutable dated economics."""

    grant_id: str
    version: int
    source_ref: str
    instrument: str
    acquired_at: RecordedAt
    max_per_proposal: Decimal
    max_concurrent: Decimal
    content_sha256: str

    def active_at(self, instrument: str, at: RecordedAt) -> bool:
        return self.instrument == instrument and self.acquired_at.value <= at.value


@dataclass(frozen=True, slots=True)
class DailyPriceLimitFact:
    instrument: str
    trading_date: TradingDate
    lower: Decimal
    upper: Decimal
    source_time: RecordedAt
    acquired_at: RecordedAt
    source_quote_sha256: str
    source_ref: str
    policy_sha256: str
    economic_sha256: str
    content_sha256: str

    @classmethod
    def freeze(
        cls,
        *,
        instrument: str,
        trading_date: TradingDate,
        lower: Decimal,
        upper: Decimal,
        source_time: RecordedAt,
        acquired_at: RecordedAt,
        source_quote_sha256: str,
        source_ref: str,
        policy_sha256: str,
        economic_sha256: str,
    ) -> DailyPriceLimitFact:
        payload = {
            "instrument": instrument,
            "trading_date": str(trading_date),
            "lower": str(lower),
            "upper": str(upper),
            "source_time": source_time.to_dict()["recorded_at"],
            "acquired_at": acquired_at.to_dict()["recorded_at"],
            "source_quote_sha256": source_quote_sha256,
            "source_ref": source_ref,
            "policy_sha256": policy_sha256,
            "economic_sha256": economic_sha256,
        }
        return cls(
            instrument,
            trading_date,
            lower,
            upper,
            source_time,
            acquired_at,
            source_quote_sha256,
            source_ref,
            policy_sha256,
            economic_sha256,
            canonical_sha256(payload),
        )

    def __post_init__(self) -> None:
        if not self.instrument or self.instrument != self.instrument.upper():
            raise ValueError("daily limit requires a canonical exact contract")
        if not self.lower.is_finite() or not self.upper.is_finite() or not 0 < self.lower < self.upper:
            raise ValueError("daily limit bounds must be positive, finite, and ordered")
        if self.source_time.value > self.acquired_at.value:
            raise ValueError("daily limit cannot be acquired before its quote")
        payload = self.to_dict()
        digest = payload.pop("content_sha256")
        if canonical_sha256(payload) != digest:
            raise ValueError("daily limit content hash differs from its source payload")

    def to_dict(self) -> dict[str, str]:
        return {
            "instrument": self.instrument,
            "trading_date": str(self.trading_date),
            "lower": str(self.lower),
            "upper": str(self.upper),
            "source_time": self.source_time.to_dict()["recorded_at"],
            "acquired_at": self.acquired_at.to_dict()["recorded_at"],
            "source_quote_sha256": self.source_quote_sha256,
            "source_ref": self.source_ref,
            "policy_sha256": self.policy_sha256,
            "economic_sha256": self.economic_sha256,
            "content_sha256": self.content_sha256,
        }


@dataclass(frozen=True, slots=True)
class DailyQuoteLineage:
    """One exact subscription sample in a certified Q4 window."""

    raw_manifest: DatasetManifest
    normalized_manifest: DatasetManifest
    quote_json: str
    subscription_key: str

    def __post_init__(self) -> None:
        if (
            self.raw_manifest.layer is not DatasetLayer.RAW
            or self.normalized_manifest.layer is not DatasetLayer.NORMALIZED_PIT
            or self.normalized_manifest.upstream_manifest_ids != (self.raw_manifest.dataset_id,)
            or self.raw_manifest.content_hash != sha256_digest(self.quote_json.encode("utf-8"))
        ):
            raise ValueError("daily quote sample lacks immutable raw and normalized lineage")
        quote = json.loads(self.quote_json)
        if (
            not isinstance(quote, dict)
            or not isinstance(quote.get("actual_contract"), str)
            or quote["actual_contract"].upper() != self.subscription_key
        ):
            raise ValueError("daily quote sample differs from exact subscription")


@dataclass(frozen=True, slots=True)
class DynamicPriceLimitContext:
    policy: DynamicPriceLimitPolicy
    economic_rule: ReviewedEconomicRule
    fact: DailyPriceLimitFact
    quote_lineage: DailyQuoteLineage | None = None
    future_economic_rules: tuple[ReviewedEconomicRule, ...] = ()
    future_policies: tuple[DynamicPriceLimitPolicy, ...] = ()
    simulation_open_grant: SimulationOpenGrant | None = None

    def reviewed_policy_for(self, trading_date: TradingDate, as_of: RecordedAt) -> DynamicPriceLimitPolicy:
        matches = tuple(policy for policy in (self.policy, *self.future_policies) if policy.covers(trading_date, as_of))
        if len(matches) != 1:
            raise ValueError("dynamic protection lacks reviewed next-session limit source")
        return matches[0]

    def reviewed_rule_for(self, trading_date: TradingDate, as_of: RecordedAt) -> ReviewedEconomicRule:
        """Select exactly one visible, reviewed economic rule for a dated close."""
        matches = tuple(
            rule
            for rule in (self.economic_rule, *self.future_economic_rules)
            if rule.instrument == self.economic_rule.instrument and rule.covers(trading_date, as_of)
        )
        if len(matches) != 1:
            raise ValueError("dynamic protection lacks reviewed next-session economics")
        return matches[0]

    def validate_quote_window(self, q4_manifest: DatasetManifest) -> None:
        lineage = self.quote_lineage
        if lineage is None or lineage.normalized_manifest.dataset_id not in q4_manifest.upstream_manifest_ids:
            raise ValueError("dynamic daily limits lack a source sample in the Q4 window")
        quote = json.loads(lineage.quote_json)
        if (
            lineage.subscription_key != self.fact.instrument
            or lineage.raw_manifest.instrument_universe != (self.fact.instrument,)
            or lineage.normalized_manifest.instrument_universe != (self.fact.instrument,)
            or Decimal(str(quote.get("lower_limit"))) != self.fact.lower
            or Decimal(str(quote.get("upper_limit"))) != self.fact.upper
            or Decimal(str(quote.get("price_tick"))) != self.economic_rule.tick_size.amount
        ):
            raise ValueError("Q4 source sample differs from immutable same-day limits")
        source_time = RecordedAt.from_datetime(datetime.fromisoformat(str(quote.get("source_time"))))
        if not (q4_manifest.coverage.start.value <= source_time.value <= q4_manifest.coverage.end.value):
            raise ValueError("daily limit source sample is outside the certified Q4 window")

    def derived_registry(self) -> ContractRuleRegistry:
        rule = self.derived_rule()
        rules = (rule,)
        digest = contract_rule_registry_content_sha256(rules)
        return ContractRuleRegistry(
            EntityId.deterministic("contract_rule_registry", digest),
            1,
            rules,
            digest,
        )

    def derived_rule(self) -> ContractRuleVersion:
        fact, economic, policy = self.fact, self.economic_rule, self.policy
        if fact.instrument != economic.instrument.reference_id:
            raise ValueError("daily limit fact belongs to another exact contract")
        if fact.economic_sha256 != economic.content_sha256 or fact.policy_sha256 != policy.content_sha256:
            raise ValueError("daily limit fact references different reviewed authorities")
        grant = self.simulation_open_grant
        if grant is not None and (
            grant.instrument != fact.instrument
            or economic.offset_rules.open_allowed
            or grant.max_per_proposal > Decimal(str(economic.limits.max_daily_open_quantity.amount))
            or grant.max_concurrent > Decimal(str(economic.limits.max_open_position.amount))
        ):
            raise ValueError("simulation OPEN grant differs from immutable daily-limit economics")
        if not economic.covers(fact.trading_date, fact.acquired_at) or not policy.covers(
            fact.trading_date, fact.acquired_at
        ):
            raise ValueError("reviewed economics or daily limit policy does not cover the quote")
        if (
            fact.source_ref != policy.source_ref
            or (fact.acquired_at.value - fact.source_time.value).total_seconds() > 30
        ):
            raise ValueError("daily limits lack a fresh approved quote source")
        tick = Decimal(str(economic.tick_size.amount))
        if fact.lower % tick != 0 or fact.upper % tick != 0:
            raise ValueError("daily limits are not aligned to the reviewed tick")
        unit = economic.tick_size.unit
        currency = economic.tick_size.currency
        scale = economic.tick_size.scale
        bounds = PriceLimitRange(Price(fact.lower, currency, unit, scale), Price(fact.upper, currency, unit, scale))
        next_day = TradingDate(fact.trading_date.value + timedelta(days=1))
        provenance = ReferenceProvenance(
            f"tqsdk:quote-collected-daily-limit:v1:{fact.content_sha256}",
            fact.acquired_at,
            None,
            fact.content_sha256,
        )
        grant_allows_open = (
            grant is not None
            and all(
                fact.trading_date.value < cutoff.value
                for cutoff in (
                    economic.delivery_restrictions.new_open_forbidden_from,
                    economic.delivery_restrictions.close_only_from,
                )
            )
            and fact.trading_date.value <= economic.last_trading_date.value
        )
        identity = f"{fact.instrument}:{fact.trading_date}:{economic.content_sha256}:{policy.content_sha256}:{fact.content_sha256}"
        if grant_allows_open and grant is not None:
            identity += f":simulation-open:{grant.content_sha256}"
        return ContractRuleVersion(
            EntityId.deterministic("contract_rule", identity),
            economic.instrument,
            RuleEffectiveInterval(fact.trading_date, next_day),
            economic.version,
            provenance,
            economic.multiplier,
            economic.tick_size,
            economic.minimum_order_quantity,
            economic.margin,
            economic.fees,
            bounds,
            economic.sessions,
            economic.last_trading_date,
            economic.delivery_restrictions,
            economic.limits,
            OffsetRules(True, economic.offset_rules.close_allowed, economic.offset_rules.close_today_allowed)
            if grant_allows_open
            else economic.offset_rules,
        )
