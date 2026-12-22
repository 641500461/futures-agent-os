"""Bounded quote qualification using the existing Q2/Q4 validators in memory."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import cast
from futures_agent_os.shared_kernel.observability import JsonValue

from futures_agent_os.reference_market_data import (
    ContractRuleRegistry,
    ContractRuleResolver,
    DatasetManifest,
    Instrument,
    InstrumentRegistry,
    MarketQualityPolicy,
    MarketSnapshot,
    PurposeFreshnessPolicy,
    contract_rule_content_sha256,
    SessionPhase,
    SnapshotPurpose,
    StoredDataset,
    TradingCalendar,
    TradingDateService,
    sha256_digest,
)
from futures_agent_os.shared_kernel import (
    EntityId,
    Failure,
    RecordedAt,
    ShanghaiTimestamp,
    canonical_sha256,
)

from futures_agent_os.reference_market_data.dynamic_price_limits import (
    ReviewedEconomicRule,
    DynamicPriceLimitPolicy,
    DailyPriceLimitFact,
    DynamicPriceLimitContext,
    DailyQuoteLineage,
)
from futures_agent_os.shared_kernel import TradingDate
from .tqsdk_pit_dataset import store_tq_quote_dataset
from .tqsdk_quote_quality import assemble_tq_market_snapshot, certify_tq_quote_window
from .tqsdk_quotes import TqQuoteFact
from .tqsdk_use_admission import TqSourceUseGrant, admit_tq_quote


class MemoryDatasetStore:
    """A short-lived immutable store discarded after one snapshot assembly."""

    def __init__(self) -> None:
        self.datasets: dict[EntityId, StoredDataset] = {}

    def put(self, dataset: StoredDataset) -> DatasetManifest:
        if dataset.manifest.content_hash != sha256_digest(dataset.content):
            raise ValueError("memory dataset content hash differs from manifest")
        existing = self.datasets.get(dataset.manifest.dataset_id)
        if existing is not None and existing != dataset:
            raise ValueError("memory dataset id conflicts with existing content")
        self.datasets[dataset.manifest.dataset_id] = dataset
        return dataset.manifest

    def get(self, dataset_id: EntityId) -> StoredDataset:
        return self.datasets[dataset_id]


class RamExecutionSnapshots:
    """Retain three source changes per admitted exact contract, with no file IO.

    The caller supplies source-reviewed instrument/rule/calendar releases.
    Failed or stale windows are rejected by the ordinary Q4 and snapshot owners.
    No trading rights or calendar facts are inferred here.
    """

    def __init__(
        self,
        *,
        registry: InstrumentRegistry,
        rules: ContractRuleRegistry,
        grants: tuple[TqSourceUseGrant, ...],
        maximum_contracts: int = 2,
    ) -> None:
        if maximum_contracts < 1:
            raise ValueError("RAM snapshot contract bound must be positive")
        self.registry = registry
        self.rules = rules
        self.grants = grants
        self.maximum_contracts = maximum_contracts
        self._facts: dict[str, deque[TqQuoteFact]] = {}
        self.last_datasets: tuple[StoredDataset, ...] = ()
        self._daily_contexts: dict[str, tuple[DynamicPriceLimitContext, TqQuoteFact]] = {}
        self._seed_sources: dict[str, tuple[TqQuoteFact, TradingDate]] = {}
        self.quality_policy = MarketQualityPolicy(
            EntityId.deterministic("market_quality_policy", "ram-live-quote-v1"),
            1,
            tuple(
                PurposeFreshnessPolicy(purpose, timedelta(seconds=5), (SessionPhase.CONTINUOUS,))
                for purpose in SnapshotPurpose
            ),
            timedelta(minutes=1),
            Decimal("0.50"),
        )

    def seed_daily_source(self, payload: dict[str, object], *, trading_date: TradingDate | str | None = None) -> None:
        """Restore the exact source quote committed with an owner event.

        This is retained daily metadata, never an execution quote or an order.
        Source grant and current instrument identity are validated at assembly.
        """
        periods = payload.get("trading_time")
        trading_time = None
        if isinstance(periods, dict):
            trading_time = {name: tuple(tuple(pair) for pair in pairs) for name, pairs in periods.items()}
        sample = TqQuoteFact(
            requested_symbol=str(payload["requested_symbol"]),
            actual_contract=str(payload["actual_contract"]),
            variety=str(payload["variety"]),
            source_time=datetime.fromisoformat(str(payload["source_time"])),
            acquired_at=datetime.fromisoformat(str(payload["acquired_at"])),
            last_price=Decimal(str(payload["last_price"])),
            bid_price=Decimal(str(payload["bid_price"])),
            ask_price=Decimal(str(payload["ask_price"])),
            bid_size=Decimal(str(payload["bid_size"])),
            ask_size=Decimal(str(payload["ask_size"])),
            source_ref=str(payload["source_ref"]),
            lower_limit=Decimal(str(payload["lower_limit"])),
            upper_limit=Decimal(str(payload["upper_limit"])),
            price_tick=Decimal(str(payload["price_tick"])),
            trading_time=trading_time,
        )
        if (
            sample.source_time.tzinfo is None
            or sample.acquired_at.tzinfo is None
            or sample.source_time > sample.acquired_at
        ):
            raise ValueError("retained daily source has invalid time ordering")
        if isinstance(trading_date, str):
            trading_date = TradingDate.parse(trading_date)
        if trading_date is None:
            source = sample.source_time.astimezone(ZoneInfo("Asia/Shanghai"))
            clock = source.strftime("%H:%M:%S")
            if not sample.trading_time or not any(
                start <= clock < end for start, end in sample.trading_time.get("day", ())
            ):
                raise ValueError("retained night source requires its committed trading date")
            trading_date = TradingDate(source.date())
        self._seed_sources[sample.actual_contract.upper()] = sample, trading_date

    def observe(self, fact: TqQuoteFact, *, calendar: TradingCalendar) -> MarketSnapshot | None:
        self.last_datasets = ()
        contract = fact.actual_contract.upper()
        as_of = RecordedAt.from_datetime(fact.acquired_at)
        reference = self.registry.resolve(contract, as_of)
        if isinstance(reference, Failure):
            raise ValueError(reference.message)
        if not isinstance(reference.target, Instrument):
            raise ValueError("RAM snapshot reference must resolve to an exact contract")
        market_time = ShanghaiTimestamp.from_iso(fact.source_time.astimezone(ZoneInfo("Asia/Shanghai")).isoformat())
        trading_date = TradingDateService(calendar).resolve(reference.target.variety, market_time, as_of)
        if isinstance(trading_date, Failure):
            raise ValueError(trading_date.message)
        rule = ContractRuleResolver(self.rules).resolve(reference.target, trading_date.trading_date, as_of)
        if isinstance(rule, Failure):
            raise ValueError(rule.message)
        if fact.lower_limit is None or fact.upper_limit is None or fact.price_tick is None:
            raise ValueError("RAM execution needs same-batch daily price bounds and tick")
        if fact.price_tick != Decimal(str(rule.rule.tick_size.amount)):
            raise ValueError("source tick differs from reviewed contract economics")
        prior_context = self._daily_contexts.get(contract)
        if prior_context is None or prior_context[0].fact.trading_date != trading_date.trading_date:
            base = rule.rule
            seeded = self._seed_sources.get(contract)
            daily_sample = seeded[0] if seeded is not None and seeded[1] == trading_date.trading_date else fact
            if daily_sample.lower_limit != fact.lower_limit or daily_sample.upper_limit != fact.upper_limit:
                raise ValueError("retained daily bounds differ from current source")
            economic_digest = contract_rule_content_sha256(base)
            economics = ReviewedEconomicRule(
                base.instrument,
                base.version,
                base.effective,
                base.provenance,
                base.multiplier,
                base.tick_size,
                base.minimum_order_quantity,
                base.margin,
                base.fees,
                base.sessions,
                base.last_trading_date,
                base.delivery_restrictions,
                base.limits,
                base.offset_rules,
                economic_digest,
            )
            if base.effective.effective_until is None:
                raise ValueError("RAM simulation needs explicit economic policy expiry")
            policy_digest = canonical_sha256({"economics": economic_digest, "source": fact.source_ref})
            policy = DynamicPriceLimitPolicy(
                "maint003-same-source-daily-limits",
                1,
                base.effective,
                TradingDate(base.effective.effective_until.value - timedelta(days=1)),
                base.provenance,
                fact.source_ref,
                policy_digest,
            )
            from futures_agent_os.reference_market_data import sha256_digest
            from futures_agent_os.shared_kernel import canonical_json_text

            source_hash = sha256_digest(
                canonical_json_text(cast(JsonValue, daily_sample.to_dict())).encode()
            ).removeprefix("sha256:")
            daily_fact = DailyPriceLimitFact.freeze(
                instrument=contract,
                trading_date=trading_date.trading_date,
                lower=fact.lower_limit,
                upper=fact.upper_limit,
                source_time=RecordedAt.from_datetime(daily_sample.source_time),
                acquired_at=RecordedAt.from_datetime(daily_sample.acquired_at),
                source_quote_sha256=source_hash,
                source_ref=fact.source_ref,
                policy_sha256=policy_digest,
                economic_sha256=economic_digest,
            )
            context = DynamicPriceLimitContext(policy, economics, daily_fact)
            prior_context = context, daily_sample
            self._daily_contexts[contract] = prior_context
            self._facts.pop(contract, None)
        context, daily_source = prior_context
        if context.fact.lower != fact.lower_limit or context.fact.upper != fact.upper_limit:
            raise ValueError("source changed same-day limits; a reviewed refresh is required")
        active_rules = context.derived_registry()
        rule = ContractRuleResolver(active_rules).resolve(reference.target, trading_date.trading_date, as_of)
        if isinstance(rule, Failure):
            raise ValueError(rule.message)
        scope = f"{reference.target.variety.exchange.value}.{reference.target.variety.code}"
        matches = tuple(grant for grant in self.grants if scope in grant.varieties)
        if len(matches) != 1:
            raise ValueError("RAM snapshots require exactly one effective source grant")
        grant = matches[0]
        admitted = admit_tq_quote(
            fact,
            registry=self.registry,
            grant=grant,
            purpose=SnapshotPurpose.EXECUTION,
            as_of=as_of,
            retain_raw=True,
        )
        if isinstance(admitted, Failure):
            raise ValueError(admitted.message)
        if contract not in self._facts:
            if len(self._facts) >= self.maximum_contracts:
                raise ValueError("RAM snapshot contract bound reached")
            self._facts[contract] = deque(maxlen=3)
        facts = self._facts[contract]
        if facts and fact.source_time <= facts[-1].source_time:
            if fact.source_time == facts[-1].source_time and (
                fact.last_price,
                fact.bid_price,
                fact.ask_price,
                fact.bid_size,
                fact.ask_size,
            ) == (
                facts[-1].last_price,
                facts[-1].bid_price,
                facts[-1].ask_price,
                facts[-1].bid_size,
                facts[-1].ask_size,
            ):
                return None
            raise ValueError("RAM snapshot source time moved backward or conflicted")
        facts.append(fact)
        if len(facts) < 3:
            return None
        stores = MemoryDatasetStore(), MemoryDatasetStore()
        datasets = []
        for sample in facts:
            sample_as_of = RecordedAt.from_datetime(sample.acquired_at)
            sample_admitted = admit_tq_quote(
                sample,
                registry=self.registry,
                grant=grant,
                purpose=SnapshotPurpose.EXECUTION,
                as_of=sample_as_of,
                retain_raw=True,
            )
            if isinstance(sample_admitted, Failure):
                raise ValueError(sample_admitted.message)
            datasets.append(
                store_tq_quote_dataset(
                    sample_admitted,
                    grant=grant,
                    rule=rule.rule,
                    root=Path("unused-memory-only"),
                    ingested_at=sample_as_of,
                    stores=stores,
                )
            )
        # The committed source quote itself proves its exact contract identity
        # at acquisition. Reconstruct only that historical metadata binding;
        # execution samples continue to use the current metadata registry.
        from futures_agent_os.reference_market_data.instrument_registry import (
            AliasMapping,
            EffectiveInterval,
            ReferenceProvenance,
            registry_content_sha256,
        )

        original_at = RecordedAt.from_datetime(daily_source.acquired_at)
        alias = AliasMapping(
            contract,
            rule.rule.instrument,
            EffectiveInterval(original_at, RecordedAt.from_datetime(original_at.value + timedelta(microseconds=1))),
            1,
            ReferenceProvenance(
                daily_source.source_ref, original_at, RecordedAt.from_datetime(daily_source.source_time)
            ),
        )
        aliases = (alias,)
        identity_hash = registry_content_sha256(aliases)
        historical_registry = InstrumentRegistry(
            EntityId.deterministic("instrument_registry", identity_hash),
            1,
            aliases,
            identity_hash,
        )
        daily_admitted = admit_tq_quote(
            daily_source,
            registry=historical_registry,
            grant=grant,
            purpose=SnapshotPurpose.EXECUTION,
            as_of=original_at,
            retain_raw=True,
        )
        if isinstance(daily_admitted, Failure):
            raise ValueError(daily_admitted.message)
        daily_dataset = store_tq_quote_dataset(
            daily_admitted,
            grant=grant,
            rule=rule.rule,
            root=Path("unused-memory-only"),
            ingested_at=original_at,
            stores=stores,
        )
        daily_raw = stores[0].get(daily_dataset.raw_manifest.dataset_id)
        context = replace(
            context,
            quote_lineage=DailyQuoteLineage(
                daily_dataset.raw_manifest,
                daily_dataset.normalized_manifest,
                daily_raw.content.decode(),
                contract,
            ),
        )
        certified = certify_tq_quote_window(
            tuple(datasets),
            root=Path("unused-memory-only"),
            as_of=as_of,
            stores=stores,
            source_context=(daily_dataset,),
        )
        snapshot = assemble_tq_market_snapshot(
            certified,
            trading_date_resolution=trading_date,
            trading_calendar=calendar,
            reference_resolution=reference,
            contract_rule_registry=active_rules,
            rule_resolution=rule,
            quality_policy=self.quality_policy,
            dynamic_price_limit_context=context,
        )
        failure = snapshot.eligible_for(SnapshotPurpose.EXECUTION)
        if failure is not None:
            raise ValueError(failure.message)
        self.last_datasets = tuple(dataset for store in stores for dataset in store.datasets.values())
        return snapshot
