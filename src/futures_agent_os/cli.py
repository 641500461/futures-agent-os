"""Local command-line entry point."""

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from futures_agent_os.decision import (
    ApprovalAction,
    ApprovalScope,
    ExecutionOrigin,
    ManualTestApprovalStore,
    PlanApproval,
    PlanApprovalStatus,
)
from futures_agent_os.health import get_health_status
from futures_agent_os.accounting_settlement import SimulationAccount
from futures_agent_os.decision import Order, OrderStatus, StopPolicy, TradeDirection
from futures_agent_os.execution_simulation import L1Bar, run_manual_shadow_episode
from futures_agent_os.shared_kernel import EntityId, RecordedAt, canonical_sha256
from futures_agent_os.channel_gateway.config import GatewayConfig
from futures_agent_os.channel_gateway.readiness import diagnose_gateway_file
from futures_agent_os.channel_gateway.runtime import GatewayRuntime
from futures_agent_os.local_trial import run_local_trial
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError, load_tq_credentials, observe_tq_quotes, read_tq_quotes
from futures_agent_os.adapters.tqsdk_quote_capture import capture_tq_quote_windows
from futures_agent_os.adapters.tqsdk_contract_metadata import read_tq_contract_metadata
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_calendar_release import load_tq_trading_calendar
from futures_agent_os.adapters.tqsdk_readiness import (
    apply_tq_reference_releases,
    build_tq_readiness,
    load_tq_source_use_grants,
)
from futures_agent_os.adapters.tqsdk_reference_gate import check_tq_reference_release
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry, single_rule_capture_map
from futures_agent_os.adapters.tqsdk_use_admission import TqUse
from futures_agent_os.shared_kernel import ShanghaiTimestamp
from futures_agent_os.adapters.grok_operator import OperatorError, OperatorPort, PROTOCOL_VERSION
from futures_agent_os.adapters.grok_service_control import (
    CONTROL_LOCK_KEY,
    LaunchdServiceControl,
    ServiceControlError,
    clear_stop,
    request_stop,
    stop_acknowledged,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="futures-agent-os")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("health", help="print the local health contract")
    operator = subcommands.add_parser("operator", help="versioned local simulation operator API")
    operator.add_argument("--database-url", default=os.environ.get("FAO_DATABASE_URL"), help="PostgreSQL URL")
    operator_actions = operator.add_subparsers(dest="operator_action", required=True)
    operator_actions.add_parser("status", help="service, account, and pending task status")
    account = operator_actions.add_parser("account", help="fixed simulation account")
    account_actions = account.add_subparsers(dest="account_action", required=True)
    for name in ("init", "status", "positions"):
        item = account_actions.add_parser(name)
        if name == "init":
            item.add_argument("--request-id", required=True)
            item.add_argument("--input", default="-", help="JSON file or - for stdin")
    for name in ("pause", "resume"):
        item = operator_actions.add_parser(name, help=f"queue {name} intent")
        item.add_argument("--request-id", required=True)
        item.add_argument("--input", default="-", help="JSON file or - for stdin")
    market = operator_actions.add_parser("market", help="certified market context")
    market_actions = market.add_subparsers(dest="market_action", required=True)
    market_actions.add_parser("context")
    replacement = market_actions.add_parser(
        "resolve-source-replacement", help="queue an audited exact feed replacement while paused"
    )
    replacement.add_argument("--request-id", required=True)
    replacement.add_argument("--input", required=True, help="JSON file or - for stdin")
    market_history = market_actions.add_parser("history", help="bounded consumed Q4 quote history for one contract")
    market_history.add_argument("--instrument", required=True, help="exact listed futures contract")
    market_history.add_argument("--as-of", default=None, help="timezone-aware ISO 8601 inclusive cutoff")
    market_history.add_argument("--trading-date", default=None, help="exact YYYY-MM-DD trading date")
    market_history.add_argument("--lookback-minutes", type=int, default=120, help="5-360 minutes (default 120)")
    market_history.add_argument("--max-records", type=int, default=100, help="1-200 latest quote records (default 100)")
    proposal = operator_actions.add_parser("proposal", help="proposal context or submit")
    proposal_actions = proposal.add_subparsers(dest="proposal_action", required=True)
    proposal_context = proposal_actions.add_parser("context")
    proposal_context.add_argument("--instrument", default=None, help="exact listed contract from claimed work payload")
    proposal_submit = proposal_actions.add_parser("submit")
    proposal_submit.add_argument("--request-id", required=True)
    proposal_submit.add_argument("--input", required=True, help="JSON file or - for stdin")
    tasks = operator_actions.add_parser("tasks", help="durable command results and Bot work claims")
    task_actions = tasks.add_subparsers(dest="tasks_action", required=True)
    tasks_action = task_actions.add_parser("status")
    tasks_action.add_argument("--task-id", required=True)
    for name in ("claim", "complete", "fail"):
        item = task_actions.add_parser(name)
        item.add_argument("--request-id", required=True)
        item.add_argument("--input", required=name != "claim", default="-", help="JSON file or - for stdin")
    review = operator_actions.add_parser("review", help="fill reviews")
    review_actions = review.add_subparsers(dest="review_action", required=True)
    review_actions.add_parser("pending")
    review_context = review_actions.add_parser("context")
    review_context.add_argument("--fill-id", required=True)
    review_submit = review_actions.add_parser("submit")
    review_submit.add_argument("--request-id", required=True)
    review_submit.add_argument("--input", required=True, help="JSON file or - for stdin")
    lessons = operator_actions.add_parser("lessons", help="query research-only lesson candidates")
    lessons_actions = lessons.add_subparsers(dest="lessons_action", required=True)
    lessons_query = lessons_actions.add_parser("query")
    lessons_query.add_argument("--instrument", default=None)
    for name in ("validate", "propose-upgrade"):
        item = lessons_actions.add_parser(name)
        item.add_argument("--request-id", required=True)
        item.add_argument("--input", required=True, help="JSON file or - for stdin")
    feedback = operator_actions.add_parser("feedback", help="record sourced user feedback")
    feedback_actions = feedback.add_subparsers(dest="feedback_action", required=True)
    feedback_submit = feedback_actions.add_parser("submit")
    feedback_submit.add_argument("--request-id", required=True)
    feedback_submit.add_argument("--input", required=True, help="JSON file or - for stdin")
    report = operator_actions.add_parser("report", help="frozen daily and weekly reports from owned facts")
    report_actions = report.add_subparsers(dest="report_action", required=True)
    report_daily = report_actions.add_parser("daily")
    report_daily.add_argument("--trading-date", default=None, help="YYYY-MM-DD; default is the latest report")
    report_daily.add_argument("--preview", action="store_true", help="unfrozen view since the latest cutoff")
    report_weekly = report_actions.add_parser("weekly", help="frozen Saturday 10:00 strategy comparison")
    report_weekly.add_argument("--week-ending", default=None, help="Saturday YYYY-MM-DD; default is the latest")
    routine = operator_actions.add_parser("routine", help="scheduled Bot routine next action and check-in")
    routine_actions = routine.add_subparsers(dest="routine_action", required=True)
    routine_actions.add_parser("next")
    routine_checkin = routine_actions.add_parser("checkin")
    routine_checkin.add_argument("--request-id", required=True)
    routine_checkin.add_argument("--input", required=True, help="JSON file or - for stdin")
    service = operator_actions.add_parser("service", help="launchd control of the dedicated simulation service")
    service_actions = service.add_subparsers(dest="service_action", required=True)
    for name in ("status", "start", "stop", "restart"):
        service_actions.add_parser(name)
    trial = subcommands.add_parser("trial", help="run a complete local simulation-only trial")
    trial.add_argument("--at", default=None, help="UTC ISO-8601 timestamp for a repeatable run")
    trial.add_argument(
        "--instrument",
        default="SHFE_RB_2701",
        help="explicit synthetic instrument id (for example SHFE_RB_2701, DCE_I_2701, CZCE_MA_610)",
    )
    trial.add_argument("--output", default=None, help="optional JSON output path")
    research = subcommands.add_parser("research", help="run the authorized SHFE AG/CU research lane")
    research.add_argument("--episode", default=None, help="frozen SHFE episode id")
    research.add_argument("--limit", type=int, default=1, help="number of frozen SHFE episodes")
    research.add_argument("--execute", action="store_true", help="invoke the configured research model")
    research.add_argument("--model", default="gpt-5.6-terra")
    research.add_argument("--effort", choices=("medium", "high", "xhigh"), default="high")
    research.add_argument("--provider", default="custom")
    research.add_argument("--timeout-seconds", type=int, default=300)
    market_data = subcommands.add_parser("market-data", help="read-only futures market-data diagnostics")
    market_data_subcommands = market_data.add_subparsers(dest="market_data_action", required=True)
    quote_probe = market_data_subcommands.add_parser("probe", help="validate TqSdk quotes without trading")
    quote_probe.add_argument("--symbols", nargs="+", required=True, help="explicit TqSdk main or listed contracts")
    quote_probe.add_argument("--timeout-seconds", type=int, default=10)
    quote_probe.add_argument("--max-age-seconds", type=int, default=120)
    quote_probe.add_argument("--credentials-file", type=Path, help="private local TqSdk TOML file (mode 0600)")
    quote_observe = market_data_subcommands.add_parser("observe", help="bounded, read-only quote quality observation")
    quote_observe.add_argument("--symbols", nargs="+", required=True, help="explicit TqSdk main or listed contracts")
    quote_observe.add_argument("--duration-seconds", type=int, default=5)
    quote_observe.add_argument("--max-updates", type=int, default=100)
    quote_observe.add_argument("--max-age-seconds", type=int, default=120)
    quote_observe.add_argument("--credentials-file", type=Path, help="private local TqSdk TOML file (mode 0600)")
    contract_probe = market_data_subcommands.add_parser(
        "contract-probe", help="inspect non-authoritative current contract metadata"
    )
    contract_probe.add_argument("--symbols", nargs="+", required=True, help="explicit TqSdk main or listed contracts")
    contract_probe.add_argument("--timeout-seconds", type=int, default=15)
    contract_probe.add_argument("--max-age-seconds", type=int, default=120)
    contract_probe.add_argument("--credentials-file", type=Path, help="private local TqSdk TOML file (mode 0600)")
    identity_probe = market_data_subcommands.add_parser(
        "identity-probe", help="build a PIT instrument-identity diagnostic without rule authority"
    )
    identity_probe.add_argument("--symbols", nargs="+", required=True, help="explicit TqSdk main or listed contracts")
    identity_probe.add_argument("--timeout-seconds", type=int, default=15)
    identity_probe.add_argument("--max-age-seconds", type=int, default=120)
    identity_probe.add_argument("--credentials-file", type=Path, help="private local TqSdk TOML file (mode 0600)")
    readiness = market_data_subcommands.add_parser(
        "readiness", help="report configured source, rule, decision, and simulation readiness"
    )
    readiness.add_argument(
        "--symbols",
        nargs="+",
        required=True,
        help="explicit TqSdk main or listed contracts",
    )
    readiness.add_argument("--timeout-seconds", type=int, default=15)
    readiness.add_argument("--max-age-seconds", type=int, default=120)
    readiness.add_argument("--credentials-file", type=Path, help="private local TqSdk TOML file (mode 0600)")
    readiness.add_argument(
        "--grant-file",
        type=Path,
        help="optional operator-reviewed TqSdk source-use grant JSON; absence remains fail-closed",
    )
    readiness.add_argument(
        "--rule-file",
        type=Path,
        help="optional complete tqsdk-contract-rule-release-v1 JSON",
    )
    readiness.add_argument(
        "--calendar-file",
        type=Path,
        help="optional dated tqsdk-trading-calendar-release-v1 JSON",
    )
    capture = market_data_subcommands.add_parser(
        "capture", help="capture grant-gated quote windows into local Q2/Q4 simulation data"
    )
    capture.add_argument("--symbols", nargs="+", required=True, help="explicit TqSdk main or listed contracts")
    capture.add_argument("--grant-file", type=Path, required=True, help="operator-reviewed TqSdk source-use grant JSON")
    capture.add_argument("--rule-file", type=Path, required=True, help="complete tqsdk-contract-rule-release-v1 JSON")
    capture.add_argument("--root", type=Path, default=Path(".runtime/tq-data"), help="local append-only data root")
    capture.add_argument("--duration-seconds", type=int, default=30)
    capture.add_argument("--min-samples", type=int, default=3)
    capture.add_argument("--max-samples", type=int, default=100)
    capture.add_argument("--max-age-seconds", type=int, default=120)
    capture.add_argument("--credentials-file", type=Path, help="private local TqSdk TOML file (mode 0600)")
    grant_check = market_data_subcommands.add_parser(
        "grant-check", help="validate a TqSdk source-use grant offline without connecting to TqSdk"
    )
    grant_check.add_argument("--grant-file", type=Path, required=True, help="operator-reviewed source-use grant JSON")
    grant_check.add_argument(
        "--required-varieties",
        nargs="+",
        required=True,
        help="canonical exchange varieties required for capture readiness",
    )
    grant_check.add_argument("--at", help="optional UTC ISO-8601 PIT check time")
    gateway = subcommands.add_parser("gateway", help="run the channel gateway")
    gateway_subcommands = gateway.add_subparsers(dest="gateway_action", required=True)
    gateway_run = gateway_subcommands.add_parser("run", help="run the Feishu long-connection gateway")
    gateway_run.add_argument("--config", help="JSON or TOML gateway config; defaults to environment")
    gateway_run.add_argument("--dry-run", action="store_true", help="validate config and print a redacted summary")
    gateway_run.add_argument(
        "--operator-state-dir",
        default=".runtime/operator",
        help="local directory for restart-safe operator review artifacts",
    )
    gateway_doctor = gateway_subcommands.add_parser("doctor", help="run read-only gateway startup diagnostics")
    gateway_doctor.add_argument("--config", required=True, help="JSON or TOML gateway config")
    manual = subcommands.add_parser("manual-test", help="simulation-only manual PlanApproval lifecycle")
    manual.add_argument("action", choices=("request", "grant", "reject", "expire", "consume", "shadow", "report"))
    manual.add_argument("--state", required=True, help="durable local state file")
    manual.add_argument("--approval-id")
    manual.add_argument("--plan-id")
    manual.add_argument("--plan-hash")
    manual.add_argument("--account-id")
    manual.add_argument("--instrument", default="SHFE_AG_2601")
    manual.add_argument("--strategy", default="strategy:manual-test")
    manual.add_argument("--session", default="DAY")
    manual.add_argument("--quantity", default="1")
    manual.add_argument("--expires-minutes", type=int, default=30)
    manual.add_argument("--basis-id")
    manual.add_argument("--at", default=None, help="UTC ISO-8601 timestamp")
    manual.add_argument("--actor", default="user:authorized")
    manual.add_argument("--entry-price", default="100")
    manual.add_argument("--stop-price", default="95")
    manual.add_argument("--exit-price", default="94")
    manual.add_argument("--report", default=None, help="durable shadow replay report path")
    return parser


def _manual_now(value: str | None) -> RecordedAt:
    if value is not None:
        return RecordedAt.parse(value)
    return RecordedAt.from_datetime(datetime.now(UTC))


def _manual_command(args: argparse.Namespace) -> int:
    store = ManualTestApprovalStore(args.state)
    now = _manual_now(args.at)
    if args.action == "request":
        if not args.plan_id or not args.account_id or not args.plan_hash:
            raise ValueError("request requires --plan-id, --account-id, and --plan-hash")
        account_id = EntityId.parse(args.account_id)
        plan_id = EntityId.parse(args.plan_id)
        approval = PlanApproval(
            EntityId.deterministic("plan_approval", f"{args.plan_id}:{args.plan_hash}:{args.actor}"),
            1,
            PlanApprovalStatus.REQUESTED,
            plan_id,
            1,
            args.plan_hash,
            account_id,
            ApprovalScope(
                account_id,
                (args.instrument,),
                (args.strategy,),
                (args.session,),
                frozenset({ApprovalAction.OPEN}),
                Decimal(args.quantity),
                now,
                RecordedAt.from_datetime(now.value + timedelta(minutes=args.expires_minutes)),
            ),
            EntityId.deterministic("approval_token", f"{args.plan_id}:{args.plan_hash}"),
            args.actor,
            RecordedAt.from_datetime(now.value + timedelta(minutes=args.expires_minutes)),
            now,
        )
        result = store.request(approval)
    else:
        if not args.approval_id:
            raise ValueError(f"{args.action} requires --approval-id")
        approval_id = EntityId.parse(args.approval_id)
        if args.action == "grant":
            result = store.decide(approval_id, PlanApprovalStatus.GRANTED, now, actor=args.actor)
        elif args.action == "reject":
            result = store.decide(approval_id, PlanApprovalStatus.REJECTED, now, actor=args.actor)
        elif args.action == "expire":
            result = store.expire(approval_id, now)
        elif args.action == "report":
            persisted_report = store.shadow_report(approval_id)
            if persisted_report is None:
                raise ValueError("no committed shadow report")
            report_path = _export_shadow_report(args, persisted_report)
            print(
                json.dumps(
                    {
                        "status": "REPORT_EXPORTED",
                        "report_path": str(report_path),
                        "report_hash": persisted_report["report_hash"],
                    },
                    sort_keys=True,
                )
            )
            return 0
        elif args.action == "consume":
            if not args.basis_id:
                raise ValueError("consume requires --basis-id")
            persisted_approval = store.get(approval_id)
            if persisted_approval is None:
                raise KeyError(f"unknown approval: {approval_id}")
            result = store.consume(
                approval_id,
                now,
                EntityId.parse(args.basis_id),
                plan_id=persisted_approval.plan_id,
                plan_version=persisted_approval.plan_version,
                plan_hash=persisted_approval.plan_hash,
                account_id=persisted_approval.account_id,
                instrument=args.instrument,
                strategy=args.strategy,
                session=args.session,
                action=ApprovalAction.OPEN,
                quantity=Decimal(args.quantity),
            )
        else:
            shadow_approval = store.get(approval_id)
            if shadow_approval is None or shadow_approval.status is not PlanApprovalStatus.CONSUMED:
                raise ValueError("shadow requires a consumed PlanApproval")
            if not shadow_approval.scope.permits(
                shadow_approval.account_id,
                args.instrument,
                args.strategy,
                args.session,
                ApprovalAction.OPEN,
                Decimal(args.quantity),
                now,
            ):
                raise ValueError("shadow arguments exceed consumed approval scope")
            manual_account = SimulationAccount(Decimal("1000"), account_id=shadow_approval.account_id)
            order = Order(
                EntityId.deterministic("order", str(shadow_approval.plan_id)),
                EntityId.deterministic("execution_plan", str(shadow_approval.plan_id)),
                args.instrument,
                TradeDirection.LONG,
                Decimal(args.quantity),
                OrderStatus.WORKING,
                created_at=now,
            )
            # The runner derives the deterministic lot identity from the open fill.
            probe = SimulationAccount(Decimal("1000"), account_id=shadow_approval.account_id)
            from futures_agent_os.execution_simulation import SimulationEngine

            opened = SimulationEngine().execute_l1(
                order,
                L1Bar(
                    Decimal(args.entry_price),
                    Decimal(args.entry_price),
                    Decimal(args.entry_price),
                    Decimal(args.entry_price),
                    Decimal(args.quantity),
                ),
                probe,
                now=now,
            )
            if opened.fill is None:
                raise ValueError("shadow entry did not fill")
            policy = StopPolicy(
                EntityId.deterministic("stop_policy", str(shadow_approval.plan_id)),
                EntityId.deterministic("position_lot", str(opened.fill.fill_id)),
                Decimal(args.stop_price),
                Decimal(args.stop_price),
            )
            # Claim only after all argument parsing and deterministic setup has
            # succeeded; malformed input must not strand the approval.
            if not store.claim_shadow(approval_id, now):
                raise ValueError("shadow approval has already been consumed")
            try:
                report: Any = run_manual_shadow_episode(
                    order,
                    manual_account,
                    open_bar=L1Bar(
                        Decimal(args.entry_price),
                        Decimal(args.entry_price),
                        Decimal(args.entry_price),
                        Decimal(args.entry_price),
                        Decimal(args.quantity),
                    ),
                    exit_bar=L1Bar(
                        Decimal(args.exit_price),
                        Decimal(args.exit_price),
                        Decimal(args.exit_price),
                        Decimal(args.exit_price),
                        Decimal(args.quantity),
                    ),
                    stop_policy=policy,
                    now=now,
                )
            except Exception:
                # A claimed shadow is deliberately not released here: without
                # a durable owner/lease token, releasing would permit a
                # second process to execute the same approval concurrently.
                raise
            if (
                getattr(report, "status", None) != "SHADOW_COMPLETED"
                or report.protective_action is None
                or report.exit_fill is None
                or report.settlement is None
            ):
                raise ValueError(f"shadow simulation incomplete: {report.status}")
            report_payload: dict[str, Any] = {
                "schema_version": "manual-shadow-report.v1",
                "approval_id": str(approval_id),
                "account_id": str(shadow_approval.account_id),
                "basis_id": str(shadow_approval.consumer_basis_id),
                "execution_origin": ExecutionOrigin.MANUAL_TEST.value,
                "plan_id": str(shadow_approval.plan_id),
                "plan_version": shadow_approval.plan_version,
                "plan_hash": shadow_approval.plan_hash,
                "open_fill_id": str(report.open_result.fill.fill_id),
                "protective_action_id": str(report.protective_action.action_id),
                "exit_fill_id": str(report.exit_fill.fill_id),
                "settlement_id": str(report.settlement.settlement_id),
                "cash": str(report.replay_cash),
                "recorded_at": now.to_dict()["recorded_at"],
                "inputs": {
                    "entry_bar": {
                        "open": args.entry_price,
                        "high": args.entry_price,
                        "low": args.entry_price,
                        "close": args.entry_price,
                        "volume": args.quantity,
                    },
                    "exit_bar": {
                        "open": args.exit_price,
                        "high": args.exit_price,
                        "low": args.exit_price,
                        "close": args.exit_price,
                        "volume": args.quantity,
                    },
                    "stop_price": args.stop_price,
                    "quantity": args.quantity,
                    "instrument": args.instrument,
                    "strategy": args.strategy,
                    "session": args.session,
                },
            }
            report_payload["report_hash"] = canonical_sha256(report_payload)
            if not store.complete_shadow(approval_id, now, report=report_payload):
                raise ValueError("shadow completion claim was lost")
            # The report is already committed with completion. Export failure
            # can be recovered with 'manual-test report', without re-execution.
            report_path = _export_shadow_report(args, report_payload)
            print(
                json.dumps(
                    {
                        "status": "SHADOW_COMPLETED",
                        "approval_id": str(approval_id),
                        "basis_id": str(shadow_approval.consumer_basis_id),
                        "execution_origin": ExecutionOrigin.MANUAL_TEST.value,
                        "fill_id": str(report.open_result.fill.fill_id),
                        "protective_action_id": str(report.protective_action.action_id),
                        "exit_fill_id": str(report.exit_fill.fill_id),
                        "settlement_id": str(report.settlement.settlement_id),
                        "cash": str(report.replay_cash),
                        "report_hash": report_payload["report_hash"],
                        "report_path": str(report_path),
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
    payload = {
        "status": result.approval.status.value,
        "approval_id": str(result.approval.approval_id),
        "changed": result.changed,
        "reason": result.reason,
    }
    if result.basis is not None:
        payload["basis_id"] = str(getattr(result.basis, "basis_id"))
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


def _export_shadow_report(args: argparse.Namespace, payload: dict[str, Any]) -> Path:
    report_path = Path(args.report) if args.report else Path(args.state).with_suffix(".shadow.json")
    if report_path.resolve() == Path(args.state).resolve():
        raise ValueError("report must not overwrite approval state")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return report_path


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "operator" and not any(item in ("-h", "--help") for item in raw_argv):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            try:
                args = build_parser().parse_args(raw_argv)
            except SystemExit:
                request_id = None
                if "--request-id" in raw_argv:
                    position = raw_argv.index("--request-id") + 1
                    request_id = raw_argv[position] if position < len(raw_argv) else None
                response = {
                    "protocol_version": PROTOCOL_VERSION,
                    "request_id": request_id,
                    "status": "FAILED",
                    "result": {"message": errors.getvalue().strip().splitlines()[-1]},
                    "error_code": "INVALID_ARGUMENTS",
                }
                print(json.dumps(response, ensure_ascii=False, sort_keys=True))
                return 2
    else:
        args = build_parser().parse_args(raw_argv)
    if args.command == "operator":
        return _operator_command(args)
    if args.command == "health":
        print(json.dumps(get_health_status().as_dict(), ensure_ascii=False, sort_keys=True))
        return 0
    if args.command == "trial":
        trial_at = RecordedAt.parse(args.at).value if args.at else None
        payload = run_local_trial(trial_at, instrument=args.instrument).as_dict()
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
        if args.output:
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(encoded + "\n", encoding="utf-8")
        print(encoded)
        return 0
    if args.command == "research":
        if args.limit < 1:
            raise ValueError("--limit must be positive")
        script = Path(__file__).resolve().parents[2] / "scripts" / "run_restricted_research.py"
        command = [
            sys.executable,
            str(script),
            "--limit",
            str(args.limit),
            "--model",
            args.model,
            "--effort",
            args.effort,
            "--provider",
            args.provider,
        ]
        if args.episode:
            command.extend(("--episode", args.episode))
        if args.timeout_seconds < 1:
            raise ValueError("--timeout-seconds must be positive")
        command.extend(("--timeout-seconds", str(args.timeout_seconds)))
        if args.execute:
            command.append("--execute")
        return subprocess.run(command, check=False).returncode
    if args.command == "market-data":
        try:
            if args.market_data_action == "grant-check":
                grants = load_tq_source_use_grants(args.grant_file)
                checked_at = RecordedAt.parse(args.at) if args.at else RecordedAt.from_datetime(datetime.now(UTC))
                required_uses = {
                    TqUse.SIMULATION_DECISION,
                    TqUse.SIMULATION_EXECUTION,
                    TqUse.LOCAL_RAW_RETENTION,
                }
                if len(args.required_varieties) != len(set(args.required_varieties)):
                    raise TqQuoteError("grant-check requires unique varieties")
                blockers: list[str] = []
                for variety in args.required_varieties:
                    matching = tuple(
                        grant
                        for grant in grants
                        if variety in grant.varieties
                        and grant.recorded_at.value <= checked_at.value < grant.effective_until.value
                        and required_uses.issubset(grant.allowed_uses)
                    )
                    if len(matching) != 1:
                        blockers.append(f"{variety}:requires_exactly_one_effective_capture_grant")
                print(
                    json.dumps(
                        {
                            "status": "TQSDK_GRANT_READY_OFFLINE" if not blockers else "TQSDK_GRANT_FAIL_CLOSED",
                            "network_access": False,
                            "execution_authority": False,
                            "checked_at": checked_at.to_dict(),
                            "required_varieties": list(args.required_varieties),
                            "capture_ready": not blockers,
                            "blockers": blockers,
                            "grants": [
                                {
                                    "source_ref": grant.source_ref,
                                    "varieties": sorted(grant.varieties),
                                    "allowed_uses": sorted(item.value for item in grant.allowed_uses),
                                    "evidence_ref": grant.evidence_ref,
                                    "evidence_sha256": grant.evidence_sha256,
                                    "recorded_at": grant.recorded_at.to_dict(),
                                    "effective_until": grant.effective_until.to_dict(),
                                    "redistribution_allowed": grant.redistribution_allowed,
                                    "environment": grant.environment,
                                }
                                for grant in grants
                            ],
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
                return 0 if not blockers else 1
            credentials = load_tq_credentials(args.credentials_file) if args.credentials_file else (None, None)
            if args.market_data_action == "capture":
                if len(args.symbols) != len(set(args.symbols)):
                    raise TqQuoteError("capture requires unique symbols")
                # Load and validate the operator grant before any metadata
                # probe can construct a TqSdk session.
                grants = load_tq_source_use_grants(args.grant_file)
                capture_candidates = tuple(
                    read_tq_contract_metadata(
                        symbol,
                        timeout_seconds=args.duration_seconds if args.duration_seconds >= 1 else 1,
                        max_age_seconds=args.max_age_seconds,
                        account=credentials[0],
                        password=credentials[1],
                    )
                    for symbol in args.symbols
                )
                registry = build_tq_instrument_registry(capture_candidates)
                reference_as_of = RecordedAt.from_datetime(datetime.now(UTC))
                rule_registry = load_tq_contract_rule_registry(
                    args.rule_file,
                    instrument_registry=registry,
                    as_of=reference_as_of,
                )
                rules = single_rule_capture_map(rule_registry)
                captured = capture_tq_quote_windows(
                    tuple(args.symbols),
                    registry=registry,
                    grants=grants,
                    rules=rules,
                    root=args.root,
                    duration_seconds=args.duration_seconds,
                    min_samples=args.min_samples,
                    max_samples=args.max_samples,
                    max_age_seconds=args.max_age_seconds,
                    account=credentials[0],
                    password=credentials[1],
                )
                print(json.dumps(captured.to_dict(), ensure_ascii=False, sort_keys=True))
                return 0
            if args.market_data_action == "readiness":
                if len(args.symbols) != len(set(args.symbols)):
                    raise TqQuoteError("readiness requires unique symbols")
                readiness_candidates = tuple(
                    read_tq_contract_metadata(
                        symbol,
                        timeout_seconds=args.timeout_seconds,
                        max_age_seconds=args.max_age_seconds,
                        account=credentials[0],
                        password=credentials[1],
                    )
                    for symbol in args.symbols
                )
                registry = build_tq_instrument_registry(readiness_candidates)
                grants = load_tq_source_use_grants(args.grant_file) if args.grant_file else ()
                from futures_agent_os.adapters.tqsdk_quotes import _identity

                requested = tuple(
                    f"{exchange.value}.{product}" for exchange, product, _ in map(_identity, args.symbols)
                )
                report = build_tq_readiness(
                    readiness_candidates,
                    required_varieties=requested,
                    registry_id=str(registry.registry_id),
                    registry_content_sha256=registry.expected_content_sha256,
                    grants=grants,
                    as_of=RecordedAt.from_datetime(datetime.now(UTC)),
                )
                if (args.rule_file is None) != (args.calendar_file is None):
                    raise TqQuoteError("readiness requires both --rule-file and --calendar-file")
                if args.rule_file is not None and args.calendar_file is not None:
                    reference_as_of = RecordedAt.from_datetime(datetime.now(UTC))
                    rule_registry = load_tq_contract_rule_registry(
                        args.rule_file,
                        instrument_registry=registry,
                        as_of=reference_as_of,
                    )
                    trading_calendar = load_tq_trading_calendar(
                        args.calendar_file,
                        instrument_registry=registry,
                        as_of=reference_as_of,
                    )
                    checks = {
                        candidate.actual_contract.upper(): check_tq_reference_release(
                            candidate,
                            instrument_registry=registry,
                            rule_registry=rule_registry,
                            trading_calendar=trading_calendar,
                            market_time=ShanghaiTimestamp.from_iso(candidate.source_time.isoformat()),
                            as_of=reference_as_of,
                        )
                        for candidate in readiness_candidates
                    }
                    report = apply_tq_reference_releases(report, checks)
                print(json.dumps(report.to_dict(), ensure_ascii=False, sort_keys=True))
                return 0 if report.ready else 1
            if args.market_data_action in ("contract-probe", "identity-probe"):
                if len(args.symbols) != len(set(args.symbols)):
                    raise TqQuoteError("metadata probe requires unique symbols")
                candidates = [
                    read_tq_contract_metadata(
                        symbol,
                        timeout_seconds=args.timeout_seconds,
                        max_age_seconds=args.max_age_seconds,
                        account=credentials[0],
                        password=credentials[1],
                    )
                    for symbol in args.symbols
                ]
                if args.market_data_action == "identity-probe":
                    registry = build_tq_instrument_registry(tuple(candidates))
                    print(
                        json.dumps(
                            {
                                "status": "PIT_INSTRUMENT_IDENTITY_ONLY",
                                "registry_id": str(registry.registry_id),
                                "release_version": registry.release_version,
                                "content_sha256": registry.expected_content_sha256,
                                "aliases": [item.alias for item in registry.aliases],
                                "rules_eligible": False,
                                "decision_eligible": False,
                                "execution_authority": False,
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                    )
                    return 0
                print(
                    json.dumps(
                        {
                            "status": "CONTRACT_METADATA_CANDIDATES",
                            "rules_eligible": False,
                            "execution_authority": False,
                            "candidates": [item.to_dict() for item in candidates],
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
                return 0
            if args.market_data_action == "observe":
                observed = observe_tq_quotes(
                    tuple(args.symbols),
                    duration_seconds=args.duration_seconds,
                    max_updates=args.max_updates,
                    max_age_seconds=args.max_age_seconds,
                    account=credentials[0],
                    password=credentials[1],
                )
                print(json.dumps(observed.to_dict(), ensure_ascii=False, sort_keys=True))
                return 0
            quotes = read_tq_quotes(
                tuple(args.symbols),
                timeout_seconds=args.timeout_seconds,
                max_age_seconds=args.max_age_seconds,
                account=credentials[0],
                password=credentials[1],
            )
        except (TqQuoteError, RuntimeError, ValueError, OSError) as error:
            print(json.dumps({"status": "FAILED_CLOSED", "reason": type(error).__name__}, sort_keys=True))
            return 1
        print(
            json.dumps(
                {
                    "status": "READ_ONLY_QUOTES_VALIDATED",
                    "execution_authority": False,
                    "quotes": [quote.to_dict() for quote in quotes],
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0
    if args.command == "gateway":
        if args.gateway_action == "doctor":
            payload = diagnose_gateway_file(args.config)
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return 0 if payload["static_ready"] is True else 1
        config = GatewayConfig.from_file(args.config) if args.config else GatewayConfig.from_env()
        if args.dry_run:
            config.validate()
            print(json.dumps(config.public_summary(), ensure_ascii=False, sort_keys=True))
            return 0
        GatewayRuntime(config, operator_state_directory=Path(args.operator_state_dir)).run()
        return 0
    if args.command == "manual-test":
        return _manual_command(args)
    return 2


def _service_control() -> LaunchdServiceControl:
    return LaunchdServiceControl()


def _service_response(action: str, database_url: str, guard: dict[str, Any]) -> dict[str, Any]:
    control = _service_control()
    port = OperatorPort()

    def envelope(status: str, result: dict[str, Any], code: str | None) -> dict[str, Any]:
        return {
            "protocol_version": PROTOCOL_VERSION,
            "request_id": None,
            "status": status,
            "result": {**result, "execution_authority": False},
            "error_code": code,
        }

    try:
        if action == "status":
            try:
                control.require_same_database(database_url)
                bound = True
            except ServiceControlError:
                bound = False
            return envelope(
                "OK",
                {
                    "launchd": control.status(),
                    "bound_to_this_database": bound,
                    "database_service": guard["database_service"],
                    "facts": guard["facts"],
                },
                None,
            )
        control.require_same_database(database_url)
        engine = create_engine(database_url, pool_pre_ping=True)
        try:
            # Session lock serializes competing local control commands; the
            # durable control row separately fences owner risk transactions.
            with engine.connect() as connection:
                connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": CONTROL_LOCK_KEY})
                connection.commit()
                try:
                    if action == "stop":
                        with connection.begin():
                            connection.execute(text("SET LOCAL ROLE fao_runtime"))
                            guard, token = request_stop(connection)
                        if token is None:
                            return envelope("FAILED", {"guard": guard}, "SERVICE_STOP_UNSAFE")
                        before = control.status()
                        if before["running"]:
                            deadline = time.monotonic() + 5
                            while True:
                                with connection.begin():
                                    connection.execute(text("SET LOCAL ROLE fao_runtime"))
                                    acknowledged = stop_acknowledged(connection, token)
                                if acknowledged:
                                    break
                                if time.monotonic() >= deadline:
                                    return envelope("FAILED", {"guard": guard}, "SERVICE_STOP_UNACKNOWLEDGED")
                                time.sleep(0.1)
                        with connection.begin():
                            connection.execute(text("SET LOCAL ROLE fao_runtime"))
                            connection.execute(
                                text("SELECT stop_token FROM fao.grok_operator_control WHERE singleton FOR UPDATE")
                            )
                            guard = port.service_guard(connection, "stop")
                        if not guard["allowed"]:
                            return envelope("FAILED", {"guard": guard}, "SERVICE_STOP_UNSAFE")
                        result = control.stop()
                        if result["after"]["loaded"]:
                            return envelope("FAILED", {"launchd": result, "guard": guard}, "SERVICE_STOP_UNVERIFIED")
                        return envelope("OK", {"launchd": result, "guard": guard}, None)
                    with connection.begin():
                        connection.execute(text("SET LOCAL ROLE fao_runtime"))
                        guard = port.service_guard(connection, action)
                    if not guard["allowed"]:
                        return envelope("FAILED", {"guard": guard}, f"SERVICE_{action.upper()}_UNSAFE")
                    result = getattr(control, action)()
                    if action == "start":
                        if not result["after"]["running"]:
                            return envelope("FAILED", {"launchd": result, "guard": guard}, "SERVICE_START_UNVERIFIED")
                        with connection.begin():
                            connection.execute(text("SET LOCAL ROLE fao_runtime"))
                            token = connection.execute(
                                text("SELECT stop_token FROM fao.grok_operator_control WHERE singleton FOR UPDATE")
                            ).scalar_one_or_none()
                            if token is not None:
                                clear_stop(connection, token)
                    return envelope("OK", {"launchd": result, "guard": guard}, None)
                finally:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": CONTROL_LOCK_KEY})
        finally:
            engine.dispose()
    except ServiceControlError as exc:
        code = "SERVICE_STOP_UNVERIFIED" if action == "stop" and exc.code == "SERVICE_STATE_UNKNOWN" else exc.code
        return envelope("FAILED", {"message": str(exc), "guard": guard}, code)


def _operator_command(args: argparse.Namespace) -> int:
    """Only enqueue and read using restricted runtime grants; stdout is one JSON object."""
    request_id = getattr(args, "request_id", None)
    try:
        if not args.database_url:
            raise OperatorError("DATABASE_UNAVAILABLE", "FAO_DATABASE_URL or --database-url is required")
        port = OperatorPort()
        engine = create_engine(args.database_url, pool_pre_ping=True)
        service_guard: dict[str, Any] | None = None
        try:
            with engine.begin() as connection:
                connection.execute(text("SET LOCAL ROLE fao_runtime"))
                action = args.operator_action
                subaction = getattr(args, f"{action}_action", None)
                if action == "service":
                    service_guard = port.service_guard(connection, str(args.service_action))
                    service_guard["database_service"] = port.status(connection)["result"]["service"]
                    response = {}
                elif action == "status":
                    response = port.status(connection)
                elif action == "report" and args.report_action == "weekly":
                    response = port.weekly_report(connection, week_ending=args.week_ending)
                elif action == "report":
                    response = port.daily_report(connection, trading_date=args.trading_date, preview=args.preview)
                elif action == "routine" and subaction == "next":
                    response = port.routine(connection)
                elif action == "account" and subaction in ("status", "positions"):
                    response = port.account(connection)
                    if subaction == "positions":
                        response["result"] = {
                            "account_id": response["result"]["account_id"],
                            "positions": response["result"]["positions"],
                        }
                elif action == "tasks" and args.tasks_action == "status":
                    response = port.task(connection, args.task_id)
                elif action == "market" and subaction == "history":
                    response = port.market_history(
                        connection,
                        instrument=args.instrument,
                        as_of=args.as_of,
                        trading_date=args.trading_date,
                        lookback_minutes=args.lookback_minutes,
                        max_records=args.max_records,
                    )
                elif action in ("market", "proposal") and subaction == "context":
                    response = port.context(connection, instrument=args.instrument if action == "proposal" else None)
                elif action == "review" and args.review_action in ("pending", "context"):
                    response = port.reviews(connection, args.fill_id if args.review_action == "context" else None)
                elif action == "lessons" and args.lessons_action == "query":
                    response = port.lessons(connection, instrument=args.instrument)
                else:
                    command = (
                        "market.resolve-source-replacement"
                        if action == "market" and subaction == "resolve-source-replacement"
                        else "account.init"
                        if action == "account"
                        else f"tasks.{args.tasks_action}"
                        if action == "tasks"
                        else "proposal.submit"
                        if action == "proposal"
                        else "review.submit"
                        if action == "review"
                        else "lesson.validate"
                        if action == "lessons" and args.lessons_action == "validate"
                        else "strategy.upgrade.propose"
                        if action == "lessons" and args.lessons_action == "propose-upgrade"
                        else "feedback.submit"
                        if action == "feedback"
                        else "routine.checkin"
                        if action == "routine"
                        else action
                    )
                    source = args.input
                    raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
                    payload = json.loads(
                        raw,
                        parse_float=lambda _: (_ for _ in ()).throw(
                            OperatorError("INVALID_INPUT", "JSON numbers with decimals must use strings")
                        ),
                    )
                    response = port.submit(connection, command, args.request_id, payload)
        finally:
            engine.dispose()
        if service_guard is not None:
            response = _service_response(args.service_action, args.database_url, service_guard)
        print(json.dumps(response, ensure_ascii=False, sort_keys=True))
        return 0 if response["status"] not in ("FAILED",) else 1
    except OperatorError as exc:
        response = {
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request_id,
            "status": "FAILED",
            "result": {"message": str(exc)},
            "error_code": exc.code,
        }
    except (OSError, json.JSONDecodeError, UnicodeError) as exc:
        response = {
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request_id,
            "status": "FAILED",
            "result": {"message": type(exc).__name__},
            "error_code": "INVALID_INPUT",
        }
    except SQLAlchemyError:
        response = {
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request_id,
            "status": "FAILED",
            "result": {},
            "error_code": "DATABASE_UNAVAILABLE",
        }
    print(json.dumps(response, ensure_ascii=False, sort_keys=True))
    return 1
