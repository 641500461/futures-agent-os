#!/usr/bin/env python3
"""Run the isolated ARCH-002 calendar-driven, research-only Main shadow."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from uuid import UUID

from sqlalchemy import create_engine

from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.agent_orchestration.arch_shadow import (
    EventCooldownSuppressed,
    MainProfile,
    ShadowOwner,
    ShadowStore,
    SourceQuoteReader,
    build_shadow_workflow,
    due_calendar_events,
)
from futures_agent_os.agent_orchestration.arch_shadow_events import SourceEventReader
from futures_agent_os.agent_orchestration.v3_durable import (
    PostgresAutonomyWorkflowRepository,
    TriggerOrigin,
)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("command", choices=("run", "qualify", "activate", "export"))
    result.add_argument("--shadow-database-url", required=True)
    result.add_argument("--source-database-url")
    result.add_argument("--calendar-file", type=Path)
    result.add_argument("--calendar-sha256")
    result.add_argument("--instrument")
    result.add_argument("--account-id", required=True)
    result.add_argument("--decision-scope", required=True)
    result.add_argument("--profile-file", type=Path)
    result.add_argument("--run-id")
    result.add_argument("--expert-config", type=Path, help="Explicit ARCH-003 qualified/activated expert registry")
    result.add_argument("--execution-policy", type=Path, help="Registered research shadow execution policy JSON")
    result.add_argument("--active-minutes", type=int, default=120)
    result.add_argument("--duration-seconds", type=int, default=120)
    result.add_argument("--tick-seconds", type=int, default=5)
    result.add_argument(
        "--event-monitoring", action="store_true", help="Opt in to bounded source MARKET/ACCOUNT/SYSTEM event ingress"
    )
    result.add_argument(
        "--source-system-symbol", help="Exact source outage alias for this instrument, if configured by the operator"
    )
    return result


def _profile(path: Path | None) -> MainProfile:
    if path is None:
        raise ValueError("profile file required")
    return MainProfile(**json.loads(path.read_text(encoding="utf-8")))


def main() -> int:
    args = parser().parse_args()
    if args.duration_seconds < 1 or args.tick_seconds < 1 or args.active_minutes < 1:
        raise ValueError("positive service bounds required")
    shadow = create_engine(args.shadow_database_url)
    store = ShadowStore(shadow)
    if args.command == "export":
        if args.run_id is None:
            raise ValueError("export requires run id")
        run = PostgresAutonomyWorkflowRepository(shadow).load(UUID(args.run_id))
        record = store.shadow_decision(run)
        if record is None:
            raise ValueError("run has no Main invocation trace")
        print(json.dumps(record, sort_keys=True))
        return 0
    source = None
    if args.command in {"run", "qualify"}:
        if not all((args.source_database_url, args.calendar_file, args.calendar_sha256, args.instrument)):
            raise ValueError("run and qualify require source database, pinned calendar, and instrument")
        source = create_engine(args.source_database_url)
        if source.url.database == shadow.url.database and source.url.host == shadow.url.host:
            raise ValueError("source and shadow databases must be distinct")
    if args.command == "qualify":
        now = datetime.now(UTC)
        events = due_calendar_events(
            args.calendar_file,
            args.calendar_sha256,
            account_id=args.account_id,
            decision_scope=args.decision_scope,
            instrument=args.instrument,
            now=now,
        )
        live = [
            event
            for event in events
            if now - event.scheduled_for.astimezone(UTC) <= timedelta(minutes=5)
            and now < event.phase_end.astimezone(UTC)
        ]
        if not live or source is None:
            raise ValueError("no current explicit calendar occurrence for Main qualification")
        facts = SourceQuoteReader(source).read(live[-1], now)
        records = facts["quote_records"]
        if (
            not isinstance(records, list)
            or not records
            or now - datetime.fromisoformat(records[0]["as_of"]) > timedelta(seconds=30)
        ):
            raise ValueError("no fresh consumed source quote for Main qualification")
        context = {
            **live[-1].payload(),
            **facts,
            "snapshot_at": now.isoformat(),
            "expired": False,
            "max_quote_age_seconds": 30,
        }
        profile = _profile(args.profile_file)
        qualification_result = store.qualify(
            profile, context, OfficialCodexAppServerTransport(codex_bin=profile.runner_binary), now
        )
        print(
            json.dumps(
                {
                    "decision": qualification_result["decision"],
                    "failure_code": qualification_result.get("failure_code"),
                    "profile_sha256": qualification_result["profile_sha256"],
                },
                sort_keys=True,
            )
        )
        return 0 if "failure_code" not in qualification_result else 2
    if args.command == "activate":
        profile = _profile(args.profile_file)
        now = datetime.now(UTC)
        store.activate(
            profile,
            account_id=args.account_id,
            decision_scope=args.decision_scope,
            active_from=now,
            active_until=now + timedelta(minutes=args.active_minutes),
        )
        print(
            json.dumps(
                {"state": "SHADOW_ACTIVE", "profile_id": profile.profile_id, "revision": profile.revision},
                sort_keys=True,
            )
        )
        return 0
    assert source is not None
    repo = PostgresAutonomyWorkflowRepository(shadow)

    def transport(request: Mapping[str, object]) -> Mapping[str, object]:
        # The active profile is resolved inside the owner immediately before call.
        binary = request.get("runner_binary")
        if not isinstance(binary, str):
            raise ValueError("active Main profile has no pinned runner")
        return dict(OfficialCodexAppServerTransport(codex_bin=binary)(request))

    coordinator = None
    if args.expert_config is not None:
        if args.execution_policy is None:
            raise ValueError("ARCH-003 requires explicit registered execution policy")
        from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry, ExpertShadowCoordinator

        coordinator = ExpertShadowCoordinator(
            ExpertRegistry(args.expert_config), transport, shadow, json.loads(args.execution_policy.read_text())
        )
    owner = ShadowOwner(repo, store, SourceQuoteReader(source), transport, expert_coordinator=coordinator)
    source_events = SourceEventReader(source) if args.event_monitoring else None
    workflow = build_shadow_workflow(repo, owner)
    worker_id = f"arch-shadow-{uuid4()}"
    deadline = time.monotonic() + args.duration_seconds
    while time.monotonic() < deadline:
        for run_id in store.pending_finalizations():
            store.finalize(repo.load(run_id))
        for run_id in store.recoverable_runs():
            try:
                recovered = workflow.run(run_id, worker_id, lease_seconds=180)
                if recovered.status.value in {"COMPLETED", "DEFERRED"}:
                    store.finalize(recovered)
            except RuntimeError:
                # Another worker may claim between the bounded query and claim.
                continue
        now = datetime.now(UTC)
        events = due_calendar_events(
            args.calendar_file,
            args.calendar_sha256,
            account_id=args.account_id,
            decision_scope=args.decision_scope,
            instrument=args.instrument,
            now=now,
        )
        for event in events:
            run = workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
            if run.status.value in {"COMPLETED", "DEFERRED"}:
                store.finalize(run)
                continue
            # Maximum configured Main deadline is bounded by a lease of three minutes.
            # A late provider result can persist an immutable artifact but cannot checkpoint
            # after the fence expires; the next worker recovers the same artifact.
            result = workflow.run(run.run_id, worker_id, lease_seconds=180)
            if result.status.value in {"COMPLETED", "DEFERRED"}:
                store.finalize(result)
            print(
                json.dumps(
                    {"run_id": str(result.run_id), "status": result.status.value, "stage": result.stage.value},
                    sort_keys=True,
                )
            )
        if source_events is not None:
            current = [
                event for event in events if event.phase_start.astimezone(UTC) <= now < event.phase_end.astimezone(UTC)
            ]
            if current:
                base = current[-1]
                for source_event in source_events.recent(
                    instrument=args.instrument,
                    account_id=args.account_id,
                    now=now,
                    system_symbol=args.source_system_symbol,
                ):
                    if (
                        not base.phase_start.astimezone(UTC)
                        <= source_event.observed_at
                        < base.phase_end.astimezone(UTC)
                    ):
                        continue
                    try:
                        run = store.enqueue_source_event(
                            repo,
                            origin=source_event.origin,
                            key=source_event.key(base),
                            payload=source_event.payload(base),
                            cooldown_key=source_event.cooldown_key(base),
                            source_event_ref=source_event.source_ref,
                        )
                    except EventCooldownSuppressed:
                        continue
                    if run.status.value in {"COMPLETED", "DEFERRED"}:
                        store.finalize(run)
                        continue
                    result = workflow.run(run.run_id, worker_id, lease_seconds=180)
                    if result.status.value in {"COMPLETED", "DEFERRED"}:
                        store.finalize(result)
                    print(
                        json.dumps(
                            {
                                "run_id": str(result.run_id),
                                "status": result.status.value,
                                "stage": result.stage.value,
                                "origin": source_event.origin.value,
                            },
                            sort_keys=True,
                        )
                    )
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(args.tick_seconds, remaining))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
