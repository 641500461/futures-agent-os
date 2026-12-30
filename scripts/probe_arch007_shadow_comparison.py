"""Read-only historical Bot versus new qualified Main; never calls a trade owner."""

from __future__ import annotations
import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import (
    ExpertRegistry,
    ExpertShadowCoordinator,
    PostgresExpertJournal,
)
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.v3_durable import (
    PostgresAutonomyWorkflowRepository,
    StageCommand,
    WorkflowStage,
    TriggerOrigin,
)
from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.learning_review.arch_learning import normalized


def export_source(engine, *, request_key=None, instrument):
    with engine.connect() as c:
        with c.begin():
            c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            row = (
                c.execute(
                    text("""SELECT d.*,o.account_id,o.instrument,o.direction,o.quantity,o.stop_price,o.rule_id,o.rule_version,
            o.plan_sha256,o.entry_lower,o.entry_upper,c.payload AS original_bot_proposal,m.snapshot_id,m.as_of,m.trading_date,m.bid_price,m.ask_price,
            e.event_time,e.available_time,e.processed_at,e.observation_sha256,e.source_ref
            FROM fao.grok_simulation_decision d JOIN fao.grok_simulation_order o USING(order_id)
            JOIN fao.grok_simulation_market_event e ON e.snapshot_sha256=d.snapshot_sha256
            JOIN fao.grok_simulation_market_mark m ON m.snapshot_id=e.snapshot_id
            JOIN fao.grok_operator_command c ON c.request_id=d.request_key AND c.command='proposal.submit'
            WHERE d.strategy_version='grok-bot-discretionary-v1' AND o.instrument=:instrument
            AND COALESCE(o.producer_claim->>'producer_id','legacy-grok-bot')='legacy-grok-bot'
            AND (CAST(:key AS text) IS NULL OR d.request_key=CAST(:key AS text))
            ORDER BY d.accepted_at DESC LIMIT 1"""),
                    {"key": request_key, "instrument": instrument},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise ValueError("NO_HISTORICAL_ACTUAL_BOT_DECISION_WITH_EXACT_SOURCE")
            result = normalized(
                {
                    key: value.astimezone(UTC).isoformat() if isinstance(value, datetime) else value
                    for key, value in row.items()
                }
            )
            if row["available_time"] > row["accepted_at"] or row["event_time"] > row["accepted_at"]:
                raise ValueError("SOURCE_WAS_NOT_AVAILABLE_AT_OLD_DECISION")
            return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source-database-url")
    p.add_argument("--source-export", type=Path)
    p.add_argument("--request-key")
    p.add_argument("--instrument", required=True)
    p.add_argument("--checkpoint-database-url", required=True)
    p.add_argument("--expert-config", type=Path, required=True)
    p.add_argument("--execution-policy", type=Path, required=True)
    p.add_argument("--decision-scope", required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if bool(args.source_database_url) == bool(args.source_export):
        p.error("exactly one source DB or frozen export required")
    target = create_engine(args.checkpoint_database_url)
    if not target.url.database or not target.url.database.startswith("fao_arch007_compare_"):
        raise ValueError("DEDICATED_COMPARISON_CHECKPOINT_DATABASE_REQUIRED")
    if args.source_export:
        source = json.loads(args.source_export.read_text())
    else:
        origin = create_engine(args.source_database_url)
        if origin.url.database == target.url.database:
            raise ValueError("SOURCE_AND_CHECKPOINT_DATABASE_MUST_DIFFER")
        source = export_source(origin, request_key=args.request_key, instrument=args.instrument.upper())
        origin.dispose()
    if source["instrument"] != args.instrument.upper():
        raise ValueError("HISTORICAL_SOURCE_OUT_OF_REQUESTED_SCOPE")
    if any(
        datetime.fromisoformat(source[key]) > datetime.fromisoformat(source["accepted_at"])
        for key in ("event_time", "available_time", "as_of")
    ):
        raise ValueError("HISTORICAL_SOURCE_LOOKAHEAD")
    now = datetime.now(UTC)
    snapshot = {
        "purpose": "RESEARCH",
        "account_id": "simulation_account_" + source["account_id"],
        "decision_scope": args.decision_scope,
        "instrument": source["instrument"],
        "snapshot_at": datetime.fromisoformat(source["accepted_at"]).astimezone(UTC).isoformat(),
        "source": "HISTORICAL_ACTUAL_BOT_SAME_FROZEN_SOURCE",
        "execution_authority": False,
        "historical_only": True,
        "current_opportunity": False,
        "old_bot_paused": True,
        "quote_records": [
            {
                k: source[k]
                for k in (
                    "snapshot_id",
                    "snapshot_sha256",
                    "observation_sha256",
                    "source_ref",
                    "event_time",
                    "available_time",
                    "processed_at",
                    "as_of",
                    "bid_price",
                    "ask_price",
                )
            }
        ],
        "quality_level": "HISTORICAL_CONSUMED_Q4_QUOTE_NOT_TRADE_BARS",
        "is_trade_bar": False,
        "has_volume_or_open_interest": False,
        "research_fields": {},
        "learning_inputs": [],
        "replay_limitations": [
            "Only original persisted bid/ask source is available; no OHLCV/volume/OI or point-in-time complete portfolio/risk reconstruction.",
            "Do not use present account balances or later fills/PnL. Missing required evidence must DEFER.",
            "Historical replay with current qualified Main contracts, not a simultaneous active Bot/newMain production comparison.",
        ],
    }
    # Original Bot judgment is withheld from new Main, preventing answer leakage.
    repo = PostgresAutonomyWorkflowRepository(target)
    run = repo.create(
        TriggerOrigin.SYSTEM,
        "arch007-comparison:" + digest(snapshot),
        {"source_sha256": digest(source), "historical_only": True},
    )
    leased = repo.claim(run.run_id, "arch007-historical-comparison", lease_seconds=180, now=now)
    command = StageCommand(
        run.run_id,
        WorkflowStage.OPPORTUNITY_SCAN,
        "arch007-historical-comparison",
        TriggerOrigin.SYSTEM,
        (),
        leased.fencing_token,
        leased.lease_owner,
    )
    journal = PostgresExpertJournal(target, command, now + timedelta(seconds=170))

    def transport(request):
        return dict(OfficialCodexAppServerTransport(codex_bin=request["runner_binary"])(request))

    with target.connect() as c:
        before = c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one()
    coordinator = ExpertShadowCoordinator(
        ExpertRegistry(args.expert_config), transport, target, json.loads(args.execution_policy.read_text())
    )
    result = coordinator.run(snapshot, now, journal, str(run.run_id))
    with target.connect() as c:
        after = c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one()
    if before != 0 or after != 0:
        raise ValueError("COMPARISON_MUST_HAVE_ZERO_ORDERS")
    output = {
        "schema_version": "arch007-historical-shadow-comparison/1",
        "evidence_scope": "HISTORICAL_ACTUAL_SOURCE_CURRENT_QUALIFIED_MAIN_REPLAY",
        "old_bot_paused": True,
        "new_live_dual_producer": False,
        "current_opportunity": False,
        "owner_submitted": False,
        "new_orders": 0,
        "run_id": str(run.run_id),
        "source_sha256": digest(source),
        "frozen_source": source,
        "new_main_snapshot": snapshot,
        "new_main_snapshot_sha256": digest(snapshot),
        "new_main_result": result,
        "differences": {
            "old_judgment": source["decision"],
            "new_judgment": result.get("decision"),
            "old_actual_quantity": source["quantity"],
            "old_actual_stop_price": source["stop_price"],
            "legacy_stop_policy_reference": {
                "code": "src/futures_agent_os/adapters/tqsdk_owner_gate.py:OwnerPlanPolicy.stop_ticks",
                "default_ticks": 2,
                "historical_rule_tick_reconstruction": "NOT_AVAILABLE_FROM_EXPORTED_ROWS; actual persisted stop is shown separately",
            },
            "new_policy": "No default 2-tick structural stop. Complete typed entry/exit/protection/risk intent plus exact three reviews required; absent/unrepresentable structure DEFER/REJECT; all effects require canonical owner, not called here.",
        },
        "evidence_refs": [
            "legacy-decision:" + source["request_key"],
            "market:snapshot:" + source["snapshot_sha256"],
            "legacy-plan:" + source["plan_sha256"],
        ]
        + ["expert-trace:" + str(run.run_id) + ":" + role for role in result.get("traces", {})],
    }
    args.output.write_text(json.dumps(normalized(output), indent=2) + "\n")
    print(
        json.dumps(
            {
                "output": str(args.output),
                "run_id": str(run.run_id),
                "source_sha256": digest(source),
                "old": source["decision"],
                "new": result.get("decision"),
                "new_orders": 0,
            }
        )
    )
    target.dispose()


if __name__ == "__main__":
    main()
