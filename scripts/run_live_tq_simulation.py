#!/usr/bin/env python3
"""Capture live TqSdk quotes and run owner-mediated local simulations."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from futures_agent_os.accounting_settlement import SimulationAccount
from futures_agent_os.adapters.tqsdk_calendar_release import load_tq_trading_calendar
from futures_agent_os.adapters.tqsdk_contract_metadata import read_tq_contract_metadata
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_quote_capture import capture_tq_quote_windows
from futures_agent_os.adapters.tqsdk_quote_quality import assemble_tq_market_snapshot
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials
from futures_agent_os.adapters.tqsdk_readiness import load_tq_source_use_grants
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.adapters.tqsdk_simulation import run_tq_simulation_cycle
from futures_agent_os.adapters.tqsdk_strategy_agent import TqQuoteStrategyPolicy
from futures_agent_os.execution_simulation import L1Bar
from futures_agent_os.learning_review import DecisionJournal
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.reference_market_data import (
    ContractRuleResolver,
    MarketQualityPolicy,
    PurposeFreshnessPolicy,
    SessionPhase,
    SnapshotPurpose,
    TradingDateService,
)
from futures_agent_os.shared_kernel import EntityId, Failure, RecordedAt, ShanghaiTimestamp


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--symbols", nargs="+", required=True)
    result.add_argument("--credentials-file", type=Path, required=True)
    result.add_argument("--grant-file", type=Path, required=True)
    result.add_argument("--rule-file", type=Path, required=True)
    result.add_argument("--calendar-file", type=Path, required=True)
    result.add_argument("--root", type=Path, default=Path(".runtime/tq-data"))
    result.add_argument("--duration-seconds", type=int, default=20)
    result.add_argument("--min-samples", type=int, default=3)
    return result


def main() -> int:
    args = parser().parse_args()
    account, password = load_tq_credentials(args.credentials_file)
    candidates = tuple(
        read_tq_contract_metadata(
            symbol,
            timeout_seconds=15,
            max_age_seconds=120,
            account=account,
            password=password,
        )
        for symbol in args.symbols
    )
    registry = build_tq_instrument_registry(candidates)
    loaded_at = RecordedAt.from_datetime(datetime.now(UTC))
    rule_registry = load_tq_contract_rule_registry(args.rule_file, instrument_registry=registry, as_of=loaded_at)
    calendar = load_tq_trading_calendar(args.calendar_file, instrument_registry=registry, as_of=loaded_at)
    grants = load_tq_source_use_grants(args.grant_file)
    captured = capture_tq_quote_windows(
        tuple(args.symbols),
        registry=registry,
        grants=grants,
        rules={rule.instrument.reference_id: rule for rule in rule_registry.rules},
        root=args.root,
        duration_seconds=args.duration_seconds,
        min_samples=args.min_samples,
        max_samples=100,
        max_age_seconds=120,
        account=account,
        password=password,
    )
    quality_policy = MarketQualityPolicy(
        EntityId.deterministic("market_quality_policy", "tqsdk-live-cycle-v1"),
        1,
        tuple(
            PurposeFreshnessPolicy(purpose, timedelta(seconds=30), (SessionPhase.CONTINUOUS,))
            for purpose in SnapshotPurpose
        ),
        timedelta(minutes=1),
        Decimal("0.50"),
    )
    results: list[dict[str, object]] = []
    for window in captured.windows:
        as_of = window.certified.manifest.as_of
        reference = registry.resolve(window.actual_contract, as_of)
        if isinstance(reference, Failure):
            raise RuntimeError(reference.message)
        market_time = ShanghaiTimestamp.from_iso(
            window.certified.latest_observation.event_time.value.astimezone(ZoneInfo("Asia/Shanghai")).isoformat()
        )
        trading_date = TradingDateService(calendar).resolve(reference.target.variety, market_time, as_of)
        if isinstance(trading_date, Failure):
            raise RuntimeError(trading_date.message)
        rule = ContractRuleResolver(rule_registry).resolve(reference.target, trading_date.trading_date, as_of)
        if isinstance(rule, Failure):
            raise RuntimeError(rule.message)
        snapshot = assemble_tq_market_snapshot(
            window.certified,
            trading_date_resolution=trading_date,
            trading_calendar=calendar,
            reference_resolution=reference,
            contract_rule_registry=rule_registry,
            rule_resolution=rule,
            quality_policy=quality_policy,
        )
        observation = window.certified.latest_observation
        if any(
            value is None
            for value in (
                observation.last_price,
                observation.bid_price,
                observation.ask_price,
                observation.bid_size,
                observation.ask_size,
            )
        ):
            raise RuntimeError("captured quote does not contain a complete top of book")
        assert observation.last_price is not None
        assert observation.bid_price is not None
        assert observation.ask_price is not None
        assert observation.bid_size is not None
        assert observation.ask_size is not None
        last = Decimal(str(observation.last_price.amount))
        bid = Decimal(str(observation.bid_price.amount))
        ask = Decimal(str(observation.ask_price.amount))
        bid_size = Decimal(str(observation.bid_size.amount))
        ask_size = Decimal(str(observation.ask_size.amount))
        if bid_size == ask_size:
            entry = last
        else:
            entry = ask if bid_size > ask_size else bid
        quantity = max(Decimal("1"), bid_size, ask_size)
        upper = Decimal(str(rule.rule.price_limits.upper_limit.amount))
        lower = Decimal(str(rule.rule.price_limits.lower_limit.amount))
        open_bar = L1Bar(entry, max(entry, bid, ask), min(entry, bid, ask), entry, quantity, upper, lower)
        exit_bar = L1Bar(last, upper, lower, last, quantity, upper, lower)
        account_id = EntityId.deterministic(
            "simulation_account", f"live:{window.actual_contract}:{as_of.value.isoformat()}"
        )
        simulation_account = SimulationAccount(
            Decimal("10000000"),
            contract_multiplier=Decimal(str(rule.rule.multiplier.amount)),
            account_id=account_id,
        )
        cycle = run_tq_simulation_cycle(
            snapshot,
            account_id=account_id,
            constitution=RiskConstitution(
                "tqsdk-live-simulation",
                1,
                "f" * 64,
                Decimal("1000"),
                Decimal("10000000"),
                Decimal("100"),
                Decimal("0.20"),
            ),
            account=simulation_account,
            open_bar=open_bar,
            exit_bar=exit_bar,
            journal=DecisionJournal(
                EntityId.deterministic("decision_journal", f"live:{window.actual_contract}:{as_of.value.isoformat()}")
            ),
            now=as_of,
            strategy_policy=TqQuoteStrategyPolicy(
                minimum_imbalance=Decimal("0.000001"),
                target_exposure=Decimal("1"),
                max_loss=Decimal("100"),
            ),
        )
        results.append(
            {
                "actual_contract": window.actual_contract,
                "snapshot_id": str(snapshot.snapshot_id),
                "snapshot_sha256": snapshot.expected_content_sha256,
                "proposal": cycle.proposal.candidate.decision.value if cycle.proposal.candidate else None,
                "status": cycle.status,
                "simulation_status": cycle.simulation.status if cycle.simulation else None,
                "reviewed": cycle.review is not None,
                "journal_entries": len(cycle.review.journal_entries) if cycle.review else 0,
                "ending_cash": str(simulation_account.state.cash),
                "open_lots": len(simulation_account.state.lots),
            }
        )
    print(
        json.dumps(
            {
                "status": "LIVE_TQSDK_SIMULATION_CYCLES_COMPLETED",
                "execution_authority": False,
                "results": results,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
