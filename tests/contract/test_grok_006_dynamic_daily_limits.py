"""Dynamic daily bounds retain a first Q4 source and a stable dated rule."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from futures_agent_os.adapters.tqsdk_pit_dataset import store_tq_quote_dataset
from futures_agent_os.adapters.tqsdk_quote_quality import certify_tq_quote_window
from futures_agent_os.reference_market_data import RuleEffectiveInterval
from futures_agent_os.reference_market_data.dynamic_price_limits import (
    DailyPriceLimitFact,
    DailyQuoteLineage,
    DynamicPriceLimitContext,
    DynamicPriceLimitPolicy,
    ReviewedEconomicRule,
)
from futures_agent_os.shared_kernel import RecordedAt, TradingDate, canonical_json_text, canonical_sha256
from test_local_008_tqsdk_pit_dataset import _AT, _fixture


def _dynamic_window(tmp_path, *, start: int = 0, prior_fact: DailyPriceLimitFact | None = None):
    _, grant, static = _fixture()
    economic = ReviewedEconomicRule(
        static.instrument,
        static.version,
        RuleEffectiveInterval(TradingDate.parse("2026-09-01"), TradingDate.parse("2027-02-01")),
        static.provenance,
        static.multiplier,
        static.tick_size,
        static.minimum_order_quantity,
        static.margin,
        static.fees,
        static.sessions,
        static.last_trading_date,
        static.delivery_restrictions,
        static.limits,
        static.offset_rules,
        "b" * 64,
    )
    policy = DynamicPriceLimitPolicy(
        "test-daily-source",
        1,
        economic.effective,
        static.last_trading_date,
        static.provenance,
        "tqsdk:quote:v1",
        "a" * 64,
    )
    stored = []
    anchor = prior_fact
    for index in range(3):
        offset = start + index
        base, _, _ = _fixture(offset)
        quote = replace(
            base.fact,
            lower_limit=Decimal("700.0"),
            upper_limit=Decimal("720.0"),
            price_tick=Decimal("0.5"),
        )
        if anchor is None:
            anchor = DailyPriceLimitFact.freeze(
                instrument=static.instrument.reference_id,
                trading_date=TradingDate.parse("2026-09-18"),
                lower=quote.lower_limit,
                upper=quote.upper_limit,
                source_time=RecordedAt.from_datetime(quote.source_time),
                acquired_at=RecordedAt.from_datetime(quote.acquired_at),
                source_quote_sha256=canonical_sha256(quote.to_dict()),
                source_ref=quote.source_ref,
                policy_sha256=policy.content_sha256,
                economic_sha256=economic.content_sha256,
            )
        context = DynamicPriceLimitContext(policy, economic, anchor)
        stored.append(
            store_tq_quote_dataset(
                replace(base, fact=quote),
                grant=grant,
                rule=context.derived_rule(),
                root=tmp_path,
                ingested_at=RecordedAt.from_datetime(_AT + timedelta(seconds=offset + 3)),
            )
        )
    assert anchor is not None
    certified = certify_tq_quote_window(
        tuple(stored),
        root=tmp_path,
        as_of=RecordedAt.from_datetime(_AT + timedelta(seconds=start + 6)),
    )
    context = replace(
        context,
        quote_lineage=DailyQuoteLineage(
            stored[0].raw_manifest,
            stored[0].normalized_manifest,
            canonical_json_text(
                replace(
                    _fixture(start)[0].fact,
                    lower_limit=Decimal("700.0"),
                    upper_limit=Decimal("720.0"),
                    price_tick=Decimal("0.5"),
                ).to_dict()
            ),
            static.instrument.reference_id,
        ),
    )
    return context, certified


def test_first_source_quote_is_member_of_q4_and_dated_rule_stays_stable(tmp_path):
    context, certified = _dynamic_window(tmp_path)
    context.validate_quote_window(certified.manifest)
    later, later_certified = _dynamic_window(tmp_path, start=10, prior_fact=context.fact)
    later.validate_quote_window(later_certified.manifest)
    assert context.derived_rule().rule_id == later.derived_rule().rule_id
    assert context.fact.content_sha256 == later.fact.content_sha256
    assert context.quote_lineage is not None and later.quote_lineage is not None
    assert context.quote_lineage.raw_manifest.content_hash != later.quote_lineage.raw_manifest.content_hash
    assert context.quote_lineage is not None
    assert context.quote_lineage.raw_manifest.content_hash == f"sha256:{context.fact.source_quote_sha256}"


def test_unrelated_or_changed_raw_quote_cannot_certify_daily_limit(tmp_path):
    context, certified = _dynamic_window(tmp_path)
    with pytest.raises(ValueError, match="source sample"):
        context.validate_quote_window(replace(certified.manifest, upstream_manifest_ids=()))
    assert context.quote_lineage is not None
    with pytest.raises(ValueError, match="immutable raw"):
        replace(context.quote_lineage, quote_json=context.quote_lineage.quote_json + " ")
