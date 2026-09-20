"""Local command-line entry point."""

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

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
    build_tq_three_variety_readiness,
    load_tq_source_use_grants,
)
from futures_agent_os.adapters.tqsdk_reference_gate import check_tq_reference_release
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.adapters.tqsdk_use_admission import TqUse
from futures_agent_os.shared_kernel import ShanghaiTimestamp


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="futures-agent-os")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("health", help="print the local health contract")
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
        "readiness", help="report layered RB/I/MA source, rule, decision, and simulation readiness"
    )
    readiness.add_argument(
        "--symbols",
        nargs="+",
        default=("KQ.m@SHFE.rb", "KQ.m@DCE.i", "KQ.m@CZCE.MA"),
        help="explicit TqSdk main or listed contracts (defaults to SHFE.RB, DCE.I, CZCE.MA)",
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
        default=("SHFE.RB", "DCE.I", "CZCE.MA"),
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
    args = build_parser().parse_args(argv)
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
                rules = {rule.instrument.reference_id: rule for rule in rule_registry.rules}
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
                report = build_tq_three_variety_readiness(
                    readiness_candidates,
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
