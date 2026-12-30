"""ARCH-002 read-only Main shadow. This module has no trading owner port.

Calendar occurrences and consumed source quotes are input facts. Shadow artifacts
and summaries live in a separate database from all market/account/order truth.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable, Mapping, Protocol, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, Connection, text

from futures_agent_os.agent_orchestration.v3_durable import (
    AutonomyWorkflowOrchestrator,
    AutonomyWorkflowRun,
    PostgresAutonomyWorkflowRepository,
    ReferenceKind,
    StageCommand,
    StageDisposition,
    StageResult,
    StateReference,
    TriggerOrigin,
    WorkflowRunStatus,
    WorkflowStage,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
MAIN_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["NO_TRADE", "DEFER"]},
        "summary": {"type": "string", "minLength": 1, "maxLength": 500},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
    },
    "required": ["decision", "summary", "evidence_refs"],
    "additionalProperties": False,
}
MAIN_PROMPT = (
    "You are the internal Quant PM in ARCH-002 research-only shadow. "
    "Use only the supplied immutable quote facts. These are sampled bid/ask marks, "
    "not transactions, bars, volume, or open interest. No experts are connected. "
    "Return only NO_TRADE or DEFER, one short summary with no numerical claim, "
    "and evidence_refs containing only supplied snapshot_id values. "
    "Never use tools, files, shell, web, MCP, skills, or another agent."
)


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True)
class CalendarEvent:
    account_id: str
    decision_scope: str
    instrument: str
    trading_date: str
    calendar_sha256: str
    calendar_version: int
    session: str
    phase_start: datetime
    phase_end: datetime
    scheduled_for: datetime
    calendar_source_ref: str

    @property
    def key(self) -> str:
        return ":".join(
            (
                "arch002",
                self.account_id,
                self.decision_scope,
                self.calendar_sha256,
                self.instrument,
                self.trading_date,
                self.session,
                utc(self.scheduled_for).isoformat(),
            )
        )

    def payload(self) -> dict[str, object]:
        return {
            "account_id": self.account_id,
            "decision_scope": self.decision_scope,
            "instrument": self.instrument,
            "trading_date": self.trading_date,
            "calendar_sha256": self.calendar_sha256,
            "calendar_version": self.calendar_version,
            "session": self.session,
            "phase_start": utc(self.phase_start).isoformat(),
            "phase_end": utc(self.phase_end).isoformat(),
            "scheduled_for": utc(self.scheduled_for).isoformat(),
            "calendar_source_ref": self.calendar_source_ref,
            "calendar_assumption": "SIMULATION_CALENDAR_ASSUMPTION"
            if "assumption" in self.calendar_source_ref.lower()
            else None,
        }


def due_calendar_events(
    calendar_path: Path,
    expected_sha256: str,
    *,
    account_id: str,
    decision_scope: str,
    instrument: str,
    now: datetime,
    offset_seconds: int = 60,
    interval_seconds: int = 600,
    missed_horizon: timedelta = timedelta(hours=3),
    max_events: int = 32,
) -> tuple[CalendarEvent, ...]:
    """Due research events within explicit continuous phases, including missed events.

    The pinned source is an approved dated Tq calendar release. No weekday or
    next-trading-day calculation is performed here.
    """
    if not account_id or not decision_scope or not instrument or offset_seconds < 0 or interval_seconds < 60:
        raise ValueError("calendar event scope and offset are required")
    raw = calendar_path.read_bytes()
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_sha256:
        raise ValueError("calendar file differs from pinned release")
    root = json.loads(raw)
    if root.get("schema_version") != "tqsdk-trading-calendar-release-v1":
        raise ValueError("unsupported calendar release")
    if not isinstance(root.get("release_version"), int) or root["release_version"] < 1:
        raise ValueError("invalid calendar release version")
    schedules = root.get("schedules")
    closures = root.get("closures")
    if not isinstance(schedules, list) or not isinstance(closures, list):
        raise ValueError("calendar release needs explicit schedules and closures")
    events: list[CalendarEvent] = []
    instant = utc(now)
    visible = [
        fact
        for fact in schedules + closures
        if utc(datetime.fromisoformat(fact["provenance"]["acquired_at"].replace("Z", "+00:00"))) <= instant
    ]
    superseded = {ref for fact in visible for ref in fact.get("supersedes", [])}
    active_closures = tuple(
        closure for closure in closures if closure in visible and closure.get("revision_ref") not in superseded
    )
    parts = instrument.upper().split(".", 1)
    match = re.match(r"[A-Z]+", parts[1]) if len(parts) == 2 else None
    variety = f"{parts[0]}.{match.group(0)}" if match is not None else ""
    for schedule in schedules:
        if schedule.get("variety") != variety:
            continue
        if schedule not in visible:
            continue
        if schedule.get("revision_ref") in superseded:
            continue
        source_ref = schedule.get("provenance", {}).get("source_ref", "")
        for session in schedule["sessions"]:
            for phase in session["phases"]:
                if phase["phase"] != "CONTINUOUS":
                    continue
                start = datetime.fromisoformat(phase["starts_at"]).astimezone(SHANGHAI)
                end = datetime.fromisoformat(phase["ends_at"]).astimezone(SHANGHAI)
                first_due = start + timedelta(seconds=offset_seconds)
                if not start < end or first_due >= end:
                    raise ValueError("invalid continuous phase occurrence")
                if any(
                    closure.get("exchange") == parts[0]
                    and start.date() <= datetime.fromisoformat(closure["calendar_date"]).date() <= end.date()
                    and utc(datetime.fromisoformat(closure["provenance"]["acquired_at"].replace("Z", "+00:00")))
                    <= instant
                    for closure in active_closures
                ):
                    continue
                due = first_due
                while due < end and utc(due) <= instant:
                    if instant - utc(due) <= missed_horizon:
                        events.append(
                            CalendarEvent(
                                account_id,
                                decision_scope,
                                instrument.upper(),
                                schedule["trading_date"],
                                actual,
                                root["release_version"],
                                session["name"],
                                start,
                                end,
                                due,
                                source_ref,
                            )
                        )
                    due += timedelta(seconds=interval_seconds)
    events.sort(key=lambda item: (item.scheduled_for, item.key))
    if len(events) > max_events:
        raise ValueError("bounded shadow event queue exceeded")
    return tuple(events)


@dataclass(frozen=True)
class MainProfile:
    profile_id: str
    revision: int
    provider: str
    model: str
    effort: str
    timeout_seconds: int
    max_tokens: int
    runner_binary: str | None = None
    prompt_binding: str = "arch-002.main-shadow.v1"
    schema_binding: str = "arch-002.no-trade-defer.v1"
    toolset_binding: str = "arch-002.empty.v1"
    workload_id: str = "decision.opportunity_synthesis"

    def __post_init__(self) -> None:
        if not self.profile_id or self.revision < 1 or not self.model or self.timeout_seconds < 1:
            raise ValueError("invalid Main profile")
        if self.effort not in {"low", "medium", "high", "xhigh"} or not re.fullmatch(r"[a-zA-Z0-9.-]+", self.model):
            raise ValueError("invalid Main model settings")
        if self.timeout_seconds > 150 or self.max_tokens < 1 or self.max_tokens > 100_000:
            raise ValueError("invalid Main token budget")
        if self.workload_id != "decision.opportunity_synthesis":
            raise ValueError("profile is not qualified for Main workload")
        if self.provider != "codex_app_server" or not self.runner_binary or not Path(self.runner_binary).is_absolute():
            raise ValueError("Main runner requires a pinned official Codex binary")
        if (self.prompt_binding, self.schema_binding, self.toolset_binding) != (
            "arch-002.main-shadow.v1",
            "arch-002.no-trade-defer.v1",
            "arch-002.empty.v1",
        ):
            raise ValueError("Main prompt/schema/tool binding mismatch")

    def payload(self) -> dict[str, object]:
        binary = Path(self.runner_binary or "")
        if not binary.is_file():
            raise ValueError("pinned Codex binary is missing")
        version = subprocess.check_output([str(binary), "--version"], text=True, timeout=10).strip()
        return {
            "config": {name: getattr(self, name) for name in self.__dataclass_fields__},
            "prompt_sha256": hashlib.sha256(MAIN_PROMPT.encode()).hexdigest(),
            "schema_sha256": digest(MAIN_SCHEMA),
            "toolset_sha256": digest([]),
            "runner_binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
            "runner_version": version,
        }


ModelTransport = Callable[[Mapping[str, object]], Mapping[str, object]]


def _qualification_matches(profile: MainProfile, receipt: Mapping[str, object]) -> bool:
    provider = receipt.get("provider_receipt")
    if not isinstance(provider, dict):
        return False
    return (
        receipt.get("profile_sha256") == digest(profile.payload())
        and receipt.get("decision") in {"NO_TRADE", "DEFER"}
        and "failure_code" not in receipt
        and provider.get("status") == "completed"
        and provider.get("model") == profile.model
        and provider.get("reasoning_effort") == profile.effort
        and provider.get("model_provider") == "openai"
        and provider.get("provider_response_observed") is True
        and provider.get("timed_out") is False
        and provider.get("reroutes") == []
        and provider.get("dynamic_calls") == []
        and provider.get("server_requests") == []
    )


def call_main(profile: MainProfile, context: Mapping[str, object], transport: ModelTransport) -> dict[str, object]:
    """Validate the exact provider turn; failed/rerouted/tool turns become DEFER."""
    try:
        profile_payload = profile.payload()
    except Exception as error:
        return {
            "decision": "DEFER",
            "summary": "Main runner unavailable",
            "evidence_refs": [],
            "failure_code": type(error).__name__,
            "provider_receipt": None,
            "profile": {"config": {name: getattr(profile, name) for name in profile.__dataclass_fields__}},
        }
    request = {
        "model": profile.model,
        "effort": profile.effort,
        "instructions": MAIN_PROMPT,
        "developer_instructions": MAIN_PROMPT,
        "input": canonical(context),
        "tools": (),
        "output_schema": MAIN_SCHEMA,
        "timeout_seconds": profile.timeout_seconds,
        "runner_binary": profile.runner_binary,
    }
    try:
        response = dict(transport(request))
        if (
            response.get("status") != "completed"
            or response.get("timed_out") is not False
            or response.get("model") != profile.model
            or response.get("model_provider") != "openai"
            or response.get("provider_response_observed") is not True
            or response.get("reasoning_effort") != profile.effort
            or response.get("reroutes") != []
            or response.get("dynamic_calls") != []
            or response.get("server_requests") != []
        ):
            raise ValueError("provider turn failed exact profile or tool policy")
        item_types = response.get("item_types")
        if (
            not isinstance(item_types, list)
            or "agentMessage" not in item_types
            or any(kind not in {"agentMessage", "reasoning", "userMessage"} for kind in item_types)
        ):
            raise ValueError("provider item receipt is missing or disallowed")
        final_texts = response.get("final_texts")
        if not isinstance(final_texts, list) or len(final_texts) != 1:
            raise ValueError("provider returned no unique final text")
        parsed = json.loads(final_texts[0])
        if not isinstance(parsed, dict) or set(parsed) != {"decision", "summary", "evidence_refs"}:
            raise ValueError("Main output fields are invalid")
        if parsed["decision"] not in {"NO_TRADE", "DEFER"}:
            raise ValueError("ARCH-002 Main cannot propose trading")
        if not isinstance(parsed["summary"], str) or not 1 <= len(parsed["summary"]) <= 500:
            raise ValueError("Main summary is invalid")
        if re.search(r"\d", parsed["summary"]):
            raise ValueError("Main summary contains ungrounded numeric prose")
        refs = parsed["evidence_refs"]
        allowed = {str(item["snapshot_id"]) for item in cast(list[dict[str, object]], context.get("quote_records", []))}
        if not isinstance(refs, list) or not refs or not set(refs) <= allowed:
            raise ValueError("Main evidence references are unknown")
        usage = response.get("usage")
        if not isinstance(usage, dict):
            raise ValueError("Main usage receipt is missing")
        required_usage = ("inputTokens", "outputTokens", "totalTokens")
        optional_usage = ("cachedInputTokens", "cacheWriteInputTokens", "reasoningOutputTokens")
        if any(type(usage.get(name)) is not int or usage[name] < 0 for name in required_usage):
            raise ValueError("Main usage receipt has invalid required tokens")
        if any(type(usage[name]) is not int or usage[name] < 0 for name in optional_usage if name in usage):
            raise ValueError("Main usage receipt has invalid optional tokens")
        if (
            usage["inputTokens"] + usage["outputTokens"] != usage["totalTokens"]
            or usage.get("cachedInputTokens", 0) > usage["inputTokens"]
            or usage.get("cacheWriteInputTokens", 0) > usage["inputTokens"]
            or usage.get("reasoningOutputTokens", 0) > usage["outputTokens"]
        ):
            raise ValueError("Main usage receipt is inconsistent")
        if usage["totalTokens"] > profile.max_tokens:
            raise ValueError("Main token budget exceeded")
        return {
            "decision": parsed["decision"],
            "summary": parsed["summary"],
            "evidence_refs": refs,
            "provider_receipt": response,
            "profile": profile_payload,
            "profile_sha256": digest(profile_payload),
        }
    except Exception as error:
        return {
            "decision": "DEFER",
            "summary": "Main provider or grounded output unavailable",
            "evidence_refs": [],
            "failure_code": type(error).__name__,
            "provider_receipt": response if "response" in locals() else None,
            "profile": profile_payload,
            "profile_sha256": digest(profile_payload),
        }


class EventCooldownSuppressed(ValueError):
    """A bounded source event bucket already has a committed trigger."""


class ShadowStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def pending_finalizations(
        self,
        limit: int = 32,
        *,
        account_id: str | None = None,
        decision_scope: str | None = None,
        instrument: str | None = None,
    ) -> tuple[UUID, ...]:
        if not 1 <= limit <= 128:
            raise ValueError("invalid shadow recovery limit")
        with self.engine.connect() as connection:
            rows = connection.execute(
                text("""SELECT r.run_id
                FROM agent_checkpoint.v3_autonomy_workflow_run r
                LEFT JOIN agent_shadow.summary_outbox o USING (run_id)
                WHERE r.current_stage='OPPORTUNITY_SCAN' AND r.run_status IN ('COMPLETED','DEFERRED')
                  AND r.trigger_origin IN ('SCHEDULE','MARKET','ACCOUNT','SYSTEM')
                  AND r.trigger_idempotency_key LIKE 'arch002:%'
                  AND (CAST(:account AS text) IS NULL OR r.trigger_payload->>'account_id'=CAST(:account AS text))
                  AND (CAST(:scope AS text) IS NULL OR r.trigger_payload->>'decision_scope'=CAST(:scope AS text))
                  AND (CAST(:instrument AS text) IS NULL OR r.trigger_payload->>'instrument'=CAST(:instrument AS text))
                  AND o.run_id IS NULL ORDER BY r.created_at,r.run_id LIMIT :limit"""),
                {"limit": limit, "account": account_id, "scope": decision_scope, "instrument": instrument},
            ).all()
        return tuple(UUID(str(row[0])) for row in rows)

    def recoverable_runs(
        self,
        limit: int = 32,
        *,
        account_id: str | None = None,
        decision_scope: str | None = None,
        instrument: str | None = None,
    ) -> tuple[UUID, ...]:
        if not 1 <= limit <= 128:
            raise ValueError("invalid shadow recovery limit")
        with self.engine.connect() as connection:
            rows = connection.execute(
                text("""SELECT run_id
                FROM agent_checkpoint.v3_autonomy_workflow_run
                WHERE run_status IN ('ACTIVE','INTERRUPTED')
                  AND trigger_origin IN ('SCHEDULE','MARKET','ACCOUNT','SYSTEM')
                  AND trigger_idempotency_key LIKE 'arch002:%'
                  AND (CAST(:account AS text) IS NULL OR trigger_payload->>'account_id'=CAST(:account AS text))
                  AND (CAST(:scope AS text) IS NULL OR trigger_payload->>'decision_scope'=CAST(:scope AS text))
                  AND (CAST(:instrument AS text) IS NULL OR trigger_payload->>'instrument'=CAST(:instrument AS text))
                  AND (lease_expires_at IS NULL OR lease_expires_at<=clock_timestamp())
                ORDER BY created_at,run_id LIMIT :limit"""),
                {"limit": limit, "account": account_id, "scope": decision_scope, "instrument": instrument},
            ).all()
        return tuple(UUID(str(row[0])) for row in rows)

    def trigger_exists(self, origin: TriggerOrigin, key: str) -> bool:
        with self.engine.connect() as connection:
            return bool(
                connection.execute(
                    text("""SELECT EXISTS (
                SELECT 1 FROM agent_checkpoint.v3_autonomy_workflow_run
                WHERE trigger_origin=:origin AND trigger_idempotency_key=:key)"""),
                    {"origin": origin.value, "key": key},
                ).scalar_one()
            )

    def enqueue_source_event(
        self,
        repository: PostgresAutonomyWorkflowRepository,
        *,
        origin: TriggerOrigin,
        key: str,
        payload: Mapping[str, object],
        cooldown_key: str,
        source_event_ref: str,
    ) -> AutonomyWorkflowRun:
        """Atomically reserve one source event per origin/scope/time bucket."""
        if origin not in {TriggerOrigin.MARKET, TriggerOrigin.ACCOUNT, TriggerOrigin.SYSTEM}:
            raise ValueError("event ingress origin is unsupported")
        with self.engine.begin() as connection:
            run = repository.create_in_connection(connection, origin, key, payload)
            connection.execute(
                text("""INSERT INTO agent_shadow.event_cooldown
                (cooldown_key,source_event_ref,run_id) VALUES (:key,:source,:run)
                ON CONFLICT DO NOTHING"""),
                {"key": cooldown_key, "source": source_event_ref, "run": run.run_id},
            )
            row = (
                connection.execute(
                    text("""SELECT source_event_ref,run_id
                FROM agent_shadow.event_cooldown WHERE cooldown_key=:key"""),
                    {"key": cooldown_key},
                )
                .mappings()
                .one()
            )
            if row["source_event_ref"] != source_event_ref or UUID(str(row["run_id"])) != run.run_id:
                # Roll back this losing workflow creation as well as its budget attempt.
                raise EventCooldownSuppressed("source event bucket already contains another event")
            return run

    def event_budget_matches(self, run_id: UUID, payload: Mapping[str, object]) -> bool:
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    text("""SELECT source_event_ref,run_id
                FROM agent_shadow.event_cooldown WHERE cooldown_key=:key"""),
                    {"key": payload["cooldown_key"]},
                )
                .mappings()
                .first()
            )
        return (
            row is not None
            and row["source_event_ref"] == payload["source_event_ref"]
            and UUID(str(row["run_id"])) == run_id
        )

    def qualify(
        self, profile: MainProfile, context: Mapping[str, object], transport: ModelTransport, now: datetime
    ) -> dict[str, object]:
        result = call_main(profile, context, transport)
        if result["decision"] == "DEFER" and "failure_code" in result:
            return result
        with self.engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO agent_shadow.main_profile
                (profile_id,revision,profile,profile_sha256,qualification_context_sha256,qualification_receipt,qualified_at)
                VALUES (:id,:revision,CAST(:profile AS jsonb),:sha,:context_sha,CAST(:receipt AS jsonb),:now)
                ON CONFLICT (profile_id,revision) DO NOTHING"""),
                {
                    "id": profile.profile_id,
                    "revision": profile.revision,
                    "profile": canonical(profile.payload()),
                    "sha": digest(profile.payload()),
                    "context_sha": digest(context),
                    "receipt": canonical(result),
                    "now": utc(now),
                },
            )
            row = (
                connection.execute(
                    text("""SELECT profile_sha256,qualification_context_sha256
                FROM agent_shadow.main_profile WHERE profile_id=:id AND revision=:revision"""),
                    {"id": profile.profile_id, "revision": profile.revision},
                )
                .mappings()
                .one()
            )
            if row["profile_sha256"] != digest(profile.payload()) or row["qualification_context_sha256"] != digest(
                context
            ):
                raise ValueError("conflicting Main qualification")
        return result

    def activate(
        self,
        profile: MainProfile,
        *,
        account_id: str,
        decision_scope: str,
        active_from: datetime,
        active_until: datetime,
    ) -> None:
        if utc(active_until) <= utc(active_from):
            raise ValueError("SHADOW activation interval is empty")
        with self.engine.begin() as connection:
            row = (
                connection.execute(
                    text("""SELECT profile,profile_sha256,qualification_receipt
                FROM agent_shadow.main_profile WHERE profile_id=:id AND revision=:revision"""),
                    {"id": profile.profile_id, "revision": profile.revision},
                )
                .mappings()
                .one()
            )
            if row["profile_sha256"] != digest(profile.payload()) or row["profile"] != profile.payload():
                raise ValueError("profile differs from qualification")
            receipt = row["qualification_receipt"]
            if not _qualification_matches(profile, receipt):
                raise ValueError("Main qualification receipt is invalid")
            connection.execute(
                text("""INSERT INTO agent_shadow.main_binding
                (account_id,decision_scope,profile_id,profile_revision,mode,activation_version,active_from,active_until)
                VALUES (:account,:scope,:id,:revision,'SHADOW',1,:start,:end)
                ON CONFLICT (account_id,decision_scope) DO UPDATE SET
                  profile_id=EXCLUDED.profile_id,profile_revision=EXCLUDED.profile_revision,
                  activation_version=agent_shadow.main_binding.activation_version+1,
                  active_from=EXCLUDED.active_from,active_until=EXCLUDED.active_until,revoked_at=NULL"""),
                {
                    "account": account_id,
                    "scope": decision_scope,
                    "id": profile.profile_id,
                    "revision": profile.revision,
                    "start": utc(active_from),
                    "end": utc(active_until),
                },
            )

    def active_binding(self, account_id: str, decision_scope: str, now: datetime) -> tuple[MainProfile, str] | None:
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    text("""SELECT p.profile,p.profile_sha256,p.qualification_receipt,b.mode,
                b.activation_version
                FROM agent_shadow.main_binding b JOIN agent_shadow.main_profile p
                ON (p.profile_id,p.revision)=(b.profile_id,b.profile_revision)
                WHERE b.account_id=:account AND b.decision_scope=:scope AND b.revoked_at IS NULL
                  AND b.active_from<=:now AND b.active_until>:now"""),
                    {"account": account_id, "scope": decision_scope, "now": utc(now)},
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        profile = MainProfile(**row["profile"]["config"])
        receipt = row["qualification_receipt"]
        if (
            row["mode"] != "SHADOW"
            or row["profile_sha256"] != digest(profile.payload())
            or not _qualification_matches(profile, receipt)
        ):
            raise ValueError("Main binding qualification is invalid")
        binding_id = f"arch-shadow:{account_id}:{decision_scope}:v{row['activation_version']}"
        return profile, binding_id

    def active_profile(self, account_id: str, decision_scope: str, now: datetime) -> MainProfile | None:
        binding = self.active_binding(account_id, decision_scope, now)
        return None if binding is None else binding[0]

    def artifact(self, run_id: UUID, kind: ReferenceKind) -> dict[str, object] | None:
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    text("""SELECT content,content_sha256 FROM agent_shadow.artifact
                WHERE run_id=:run AND kind=:kind"""),
                    {"run": run_id, "kind": kind.value},
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        if digest(row["content"]) != row["content_sha256"]:
            raise ValueError("shadow artifact content drift")
        return dict(row["content"])

    def put_artifact(self, command: StageCommand, kind: ReferenceKind, content: Mapping[str, object]) -> StateReference:
        run_id = command.run_id
        sha = digest(content)
        with self.engine.begin() as connection:
            lease = (
                connection.execute(
                    text("""SELECT fencing_token,lease_owner,lease_expires_at,
                clock_timestamp() AS db_now FROM agent_checkpoint.v3_autonomy_workflow_run
                WHERE run_id=:run FOR UPDATE"""),
                    {"run": run_id},
                )
                .mappings()
                .one()
            )
            if (
                command.lease_owner is None
                or lease["lease_owner"] != command.lease_owner
                or lease["fencing_token"] != command.fencing_token
                or lease["lease_expires_at"] is None
                or lease["lease_expires_at"] <= lease["db_now"]
            ):
                raise RuntimeError("stale or expired shadow artifact writer")
            connection.execute(
                text("""INSERT INTO agent_shadow.artifact(run_id,kind,content,content_sha256)
                VALUES (:run,:kind,CAST(:content AS jsonb),:sha) ON CONFLICT DO NOTHING"""),
                {"run": run_id, "kind": kind.value, "content": canonical(content), "sha": sha},
            )
            row = (
                connection.execute(
                    text("""SELECT content,content_sha256 FROM agent_shadow.artifact
                WHERE run_id=:run AND kind=:kind"""),
                    {"run": run_id, "kind": kind.value},
                )
                .mappings()
                .one()
            )
            if digest(row["content"]) != row["content_sha256"]:
                raise ValueError("shadow artifact content drift")
        return StateReference(kind, f"arch-shadow:{run_id}:{kind.value}", 1, row["content_sha256"])

    def _terminal_artifacts(self, run: AutonomyWorkflowRun) -> tuple[dict[str, object], dict[str, object]]:
        if run.stage is not WorkflowStage.OPPORTUNITY_SCAN or run.status not in {
            WorkflowRunStatus.COMPLETED,
            WorkflowRunStatus.DEFERRED,
        }:
            raise ValueError("shadow run has no terminal decision")
        snapshot = self.artifact(run.run_id, ReferenceKind.SNAPSHOT)
        result = self.artifact(run.run_id, ReferenceKind.OPPORTUNITY_SCAN)
        snapshot_ref = run.reference(ReferenceKind.SNAPSHOT)
        result_ref = run.reference(ReferenceKind.OPPORTUNITY_SCAN)
        if (
            snapshot is None
            or result is None
            or snapshot_ref is None
            or result_ref is None
            or snapshot_ref.sha256 != digest(snapshot)
            or result_ref.sha256 != digest(result)
            or result.get("snapshot_sha256") != digest(snapshot)
        ):
            raise ValueError("terminal shadow references differ from artifacts")
        return snapshot, result

    def finalize(self, run: AutonomyWorkflowRun) -> None:
        """Publish exactly one local RECORDED summary after terminal checkpoint."""
        _, result = self._terminal_artifacts(run)
        decision = str(result["decision"])
        summary = str(result["summary"])
        if run.status is WorkflowRunStatus.DEFERRED and decision != "DEFER":
            decision, summary = "DEFER", "Main activation changed before completion"
        with self.engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO agent_shadow.summary_outbox
                (run_id,artifact_sha256,decision,summary) VALUES (:run,:sha,:decision,:summary)
                ON CONFLICT DO NOTHING"""),
                {"run": run.run_id, "sha": digest(result), "decision": decision, "summary": summary},
            )
            row = (
                connection.execute(
                    text("""SELECT artifact_sha256,decision,summary
                FROM agent_shadow.summary_outbox WHERE run_id=:run"""),
                    {"run": run.run_id},
                )
                .mappings()
                .one()
            )
            if row["artifact_sha256"] != digest(result) or row["decision"] != decision or row["summary"] != summary:
                raise ValueError("conflicting shadow summary replay")

    def shadow_decision(self, run: AutonomyWorkflowRun) -> dict[str, object] | None:
        """Reconstruct the frozen ARCH-001 handoff record from durable artifacts."""
        snapshot, result = self._terminal_artifacts(run)
        if "internal_runtime" in result:
            internal = cast(dict[str, object], result["internal_runtime"])
            return {
                "contract_version": "arch007-internal-episode/1",
                "record_type": "INTERNAL_SIMULATION_EPISODE",
                "workflow_run_id": str(run.run_id),
                "result": result,
                "outcome": internal.get("outcome"),
                "side_effects": []
                if internal.get("order_id") is None
                else [
                    {
                        "canonical_order_id": str(internal["order_id"]),
                        "intent_request_key": "arch007:" + str(run.run_id),
                    }
                ],
            }
        if result.get("contract_version") == "arch-003.expert-shadow.v1":
            return {
                "contract_version": result["contract_version"],
                "record_type": "SHADOW_DECISION",
                "workflow_run_id": str(run.run_id),
                "result": result,
                "outcome": "DEFER" if run.status is WorkflowRunStatus.DEFERRED else result["decision"],
                "side_effects": [],
            }
        if result.get("profile_sha256") is None:
            return None
        decision = "DEFER" if run.status is WorkflowRunStatus.DEFERRED else str(result["decision"])
        reason = "Main activation changed before completion" if decision != result["decision"] else result["summary"]
        profile = cast(dict[str, object], cast(dict[str, object], result["profile"])["config"])
        return {
            "contract_version": "architecture-restoration-v1",
            "record_type": "SHADOW_DECISION",
            "trigger": {
                "origin": run.trigger_origin.value,
                "idempotency_key": run.trigger_idempotency_key,
                "occurred_at": snapshot["scheduled_for"],
                "trading_date": snapshot["trading_date"],
                "account_id": snapshot["account_id"],
                "decision_scope": snapshot["decision_scope"],
            },
            "context_refs": [
                {
                    "artifact_id": f"arch-shadow:{run.run_id}:SNAPSHOT",
                    "content_sha256": digest(snapshot),
                    "as_of": snapshot["snapshot_at"],
                    "purpose": "RESEARCH",
                    "quality_level": snapshot.get("quality_level", "NOT_APPLICABLE"),
                }
            ],
            "run": {
                "workflow_run_id": str(run.run_id),
                "main_trace_ref": f"arch-shadow:{run.run_id}:OPPORTUNITY_SCAN",
                "profile_id": profile["profile_id"],
                "profile_sha256": result["profile_sha256"],
                "activation_binding_id": result["activation_binding_id"],
                "prompt_ref": profile["prompt_binding"],
                "toolset_ref": profile["toolset_binding"],
                "output_schema_ref": profile["schema_binding"],
                "started_at": result["started_at"],
                "finished_at": result["finished_at"],
            },
            "decision": {"outcome": decision, "reason": reason, "proposal_ref": None},
            "side_effects": [],
        }


class SourceQuoteReader:
    """Read consumed market facts with a transaction-level read-only guarantee."""

    def __init__(
        self,
        engine: Engine,
        *,
        owner_projection: Callable[[Connection, CalendarEvent, datetime], dict[str, object]] | None = None,
        research_projection: Callable[[Connection, CalendarEvent, datetime], dict[str, object]] | None = None,
        market_projection: Callable[[Connection, CalendarEvent, datetime], dict[str, object]] | None = None,
    ) -> None:
        self.engine = engine
        self.owner_projection = owner_projection
        self.research_projection = research_projection
        self.market_projection = market_projection

    def read_review(self, payload: Mapping[str, object], now: datetime) -> dict[str, object]:
        from futures_agent_os.learning_review.live_trade_reviews import read_live_trade_reviews

        with self.engine.connect() as connection, connection.begin():
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            cutoff = utc(connection.execute(text("SELECT clock_timestamp()")).scalar_one())
            reviews = read_live_trade_reviews(
                connection,
                account_id=str(payload["account_id"]),
                instrument=str(payload["instrument"]),
                decision_scope=str(payload["decision_scope"]),
                as_of=cutoff,
            )
        expected_refs = set(cast(list[str], payload["review_refs"]))
        reviews = [item for item in reviews if item["review_ref"] in expected_refs]
        return {
            **payload,
            "snapshot_at": cutoff.isoformat(),
            "quote_records": [],
            "learning_inputs": [],
            "trade_review_inputs": reviews,
            "source": "committed_closed_trade_owner_facts",
            "purpose": "POST_TRADE_REVIEW",
            "review_only": True,
            "expired": False,
            "execution_authority": False,
        }

    def read(self, event: CalendarEvent, now: datetime) -> dict[str, object]:
        from futures_agent_os.learning_review.arch_learning import read_learning_inputs

        owner_facts: dict[str, object] = {}
        projected_market: dict[str, object] = {}
        with self.engine.connect() as connection:
            with connection.begin():
                if self.owner_projection is None and self.research_projection is None:
                    connection.execute(text("SET TRANSACTION READ ONLY"))
                else:
                    connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                    boundary = (
                        connection.execute(
                            text("SELECT clock_timestamp() AS cutoff, pg_current_snapshot()::text AS mvcc")
                        )
                        .mappings()
                        .one()
                    )
                    now = utc(boundary["cutoff"])
                rows = (
                    connection.execute(
                        text("""SELECT m.snapshot_id,m.as_of,m.bid_price,m.ask_price,
                    e.snapshot_sha256,e.observation_sha256,e.source_ref,e.event_time,
                    e.available_time,e.processed_at FROM fao.grok_simulation_market_mark m
                    JOIN fao.grok_simulation_market_event e USING (snapshot_id)
                    WHERE m.instrument=:instrument AND m.trading_date=:day AND m.as_of<=:now
                      AND e.status='CONSUMED' AND e.processed_at<=:now
                      AND e.event_time<=:now AND e.available_time<=:now
                    ORDER BY m.as_of DESC,m.consume_seq DESC LIMIT 3"""),
                        {
                            "instrument": event.instrument,
                            "day": event.trading_date,
                            "now": utc(now),
                        },
                    )
                    .mappings()
                    .all()
                )
                try:
                    UUID(event.account_id.removeprefix("simulation_account_"))
                except ValueError:
                    # Legacy research-only shadow scopes need not name a canonical
                    # simulation account. They have no owned learning results.
                    learning_inputs = []
                else:
                    learning_inputs = read_learning_inputs(
                        connection, account_id=event.account_id, instrument=event.instrument, as_of=utc(now)
                    )
                if self.market_projection is not None:
                    projected_market = self.market_projection(connection, event, now)
                if self.owner_projection is not None:
                    owner_facts = self.owner_projection(connection, event, now)
                if self.research_projection is not None:
                    owner_facts.update(self.research_projection(connection, event, now))
                if self.owner_projection is not None or self.research_projection is not None:
                    owner_facts.update(
                        snapshot_at=now.isoformat(),
                        source_read_snapshot={
                            "isolation": "REPEATABLE_READ_READ_ONLY",
                            "cutoff": now.isoformat(),
                            "mvcc_snapshot": boundary["mvcc"],
                            "materialized_at": utc(
                                connection.execute(text("SELECT clock_timestamp()")).scalar_one()
                            ).isoformat(),
                        },
                    )
        total_learning = max(
            [int(item.get("selection_total_count", len(learning_inputs))) for item in learning_inputs], default=0
        )
        selected_learning = learning_inputs[-100:]
        learning_selection = {
            "policy": "MOST_RECENT_100_BY_RECORDED_AT_AND_RESULT_REF",
            "total": total_learning,
            "selected": len(selected_learning),
            "omitted_count": max(0, total_learning - len(selected_learning)),
            "limitations": ["Omitted historical results may include applicable REJECT; candidate readiness is blocked"]
            if total_learning > len(selected_learning)
            else [],
        }
        records = []
        for row in rows:
            if (
                row["bid_price"] > row["ask_price"]
                or utc(row["as_of"]) > utc(now)
                or utc(row["event_time"]) > utc(now)
                or utc(row["available_time"]) > utc(now)
            ):
                raise ValueError("invalid source quote")
            records.append(
                {
                    "snapshot_id": f"market_snapshot_{row['snapshot_id']}",
                    "snapshot_sha256": row["snapshot_sha256"],
                    "observation_sha256": row["observation_sha256"],
                    "source_ref": row["source_ref"],
                    "event_time": utc(row["event_time"]).isoformat(),
                    "available_time": utc(row["available_time"]).isoformat(),
                    "as_of": utc(row["as_of"]).isoformat(),
                    "processed_at": utc(row["processed_at"]).isoformat(),
                    "bid_price": str(row["bid_price"]),
                    "ask_price": str(row["ask_price"]),
                }
            )
        result = {
            **owner_facts,
            "quote_records": records,
            "learning_inputs": selected_learning,
            "learning_input_selection": learning_selection,
            "source": "consumed_q4_bid_ask_marks",
            "quality_level": "Q4_EXECUTION",
            "purpose": "RESEARCH",
            "is_trade_bar": False,
            "has_volume_or_open_interest": False,
            "quote_flags_scope": "quote_records_only",
            "execution_authority": False,
            **projected_market,
        }
        if "proposal_reference_parameters" in result:
            from futures_agent_os.reference_market_data.proposal_reference import proposal_reference_inputs

            result["proposal_reference_inputs"] = proposal_reference_inputs(
                cast(dict[str, object], result.pop("proposal_reference_parameters")),
                cast(list[dict[str, object]], result["quote_records"]),
                cast(dict[str, object] | None, result.pop("proposal_simulation_rule", None)),
            )
        return result


class ExpertCoordinator(Protocol):
    def __call__(self, command: StageCommand, snapshot: Mapping[str, object], now: datetime) -> dict[str, object]: ...
    def validate_result(self, result: Mapping[str, object], snapshot: Mapping[str, object], now: datetime) -> bool: ...


class ShadowOwner:
    """Only two stage handlers exist; trading stages raise before any side effect."""

    def __init__(
        self,
        repository: PostgresAutonomyWorkflowRepository,
        store: ShadowStore,
        source: SourceQuoteReader,
        transport: ModelTransport,
        *,
        max_lateness: timedelta = timedelta(minutes=5),
        max_quote_age: timedelta = timedelta(seconds=30),
        expert_coordinator: ExpertCoordinator | None = None,
    ) -> None:
        self.repository, self.store, self.source, self.transport = repository, store, source, transport
        self.max_lateness, self.max_quote_age = max_lateness, max_quote_age
        self.expert_coordinator = expert_coordinator

    def execute(self, command: StageCommand) -> StageResult:
        if command.stage not in {WorkflowStage.SNAPSHOT, WorkflowStage.OPPORTUNITY_SCAN}:
            raise PermissionError("shadow owner has no trading stage")
        run = self.repository.load(command.run_id)
        payload = self.repository.trigger_payload(command.run_id)
        if payload.get("work_kind") == "POST_TRADE_REVIEW":
            expected = {"work_kind", "account_id", "decision_scope", "instrument", "review_refs", "scheduled_for"}
            if set(payload) != expected or run.trigger_origin is not TriggerOrigin.ACCOUNT:
                raise ValueError("post-trade review trigger is not exact")
            if command.stage is WorkflowStage.SNAPSHOT:
                existing = self.store.artifact(command.run_id, ReferenceKind.SNAPSHOT)
                if existing is None:
                    existing = self.source.read_review(payload, datetime.now(UTC))
                ref = self.store.put_artifact(command, ReferenceKind.SNAPSHOT, existing)
                return StageResult(StageDisposition.ADVANCE, (ref,))
            existing = self.store.artifact(command.run_id, ReferenceKind.OPPORTUNITY_SCAN)
            snapshot = self.store.artifact(command.run_id, ReferenceKind.SNAPSHOT)
            if snapshot is None:
                raise ValueError("post-trade review source is missing")
            if existing is None:
                existing = self._decide(command, snapshot, datetime.now(UTC))
            ref = self.store.put_artifact(command, ReferenceKind.OPPORTUNITY_SCAN, existing)
            return StageResult(StageDisposition.ADVANCE, (ref,))
        required = {
            "account_id",
            "decision_scope",
            "instrument",
            "trading_date",
            "calendar_sha256",
            "calendar_version",
            "session",
            "phase_start",
            "phase_end",
            "scheduled_for",
            "calendar_source_ref",
            "calendar_assumption",
        }
        extra = {
            "event_origin",
            "source_event_ref",
            "source_event_sha256",
            "source_event_at",
            "event_facts",
            "cooldown_key",
        }
        if not run.trigger_idempotency_key.startswith("arch002:"):
            raise ValueError("shadow owner requires ARCH-002 trigger")
        if run.trigger_origin is TriggerOrigin.SCHEDULE:
            if set(payload) != required:
                raise ValueError("shadow schedule payload is not exact")
        elif run.trigger_origin in {TriggerOrigin.MARKET, TriggerOrigin.ACCOUNT, TriggerOrigin.SYSTEM}:
            if (
                set(payload) != required | extra
                or payload["event_origin"] != run.trigger_origin.value
                or not isinstance(payload["event_facts"], dict)
                or payload["source_event_sha256"] != digest(payload["event_facts"])
                or payload["source_event_at"] != payload["scheduled_for"]
                or run.trigger_idempotency_key != f"{payload['cooldown_key']}:{digest(payload['source_event_ref'])}"
            ):
                raise ValueError("shadow source event payload is not exact")
        else:
            raise ValueError("shadow trigger origin is unsupported")
        now = datetime.now(UTC)
        if command.stage is WorkflowStage.SNAPSHOT:
            existing = self.store.artifact(command.run_id, ReferenceKind.SNAPSHOT)
            if existing is None:
                due = datetime.fromisoformat(str(payload["scheduled_for"]))
                end = datetime.fromisoformat(str(payload["phase_end"]))
                expired = now - due > self.max_lateness or now >= end
                event = CalendarEvent(
                    str(payload["account_id"]),
                    str(payload["decision_scope"]),
                    str(payload["instrument"]),
                    str(payload["trading_date"]),
                    str(payload["calendar_sha256"]),
                    int(str(payload["calendar_version"])),
                    str(payload["session"]),
                    datetime.fromisoformat(str(payload["phase_start"])),
                    end,
                    due,
                    str(payload["calendar_source_ref"]),
                )
                facts = (
                    {"quote_records": [], "source": "expired_event", "execution_authority": False}
                    if expired
                    else self.source.read(event, now)
                )
                existing = {
                    **payload,
                    **facts,
                    "snapshot_at": facts.get("snapshot_at", now.isoformat()),
                    "expired": expired,
                    "max_quote_age_seconds": int(self.max_quote_age.total_seconds()),
                }
            ref = self.store.put_artifact(command, ReferenceKind.SNAPSHOT, existing)
            return StageResult(StageDisposition.ADVANCE, (ref,))
        existing = self.store.artifact(command.run_id, ReferenceKind.OPPORTUNITY_SCAN)
        snapshot = self.store.artifact(command.run_id, ReferenceKind.SNAPSHOT)
        if snapshot is None:
            raise ValueError("missing shadow snapshot")
        if existing is None:
            existing = self._decide(command, snapshot, now)
        elif existing.get("snapshot_sha256") != digest(snapshot):
            raise ValueError("shadow result differs from immutable source snapshot")
        ref = self.store.put_artifact(command, ReferenceKind.OPPORTUNITY_SCAN, existing)
        return StageResult(StageDisposition.ADVANCE, (ref,))

    def _decide(self, command: StageCommand, snapshot: Mapping[str, object], now: datetime) -> dict[str, object]:
        run_id = command.run_id
        if "cooldown_key" in snapshot and not self.store.event_budget_matches(run_id, snapshot):
            return {
                "decision": "DEFER",
                "summary": "Source event budget was not reserved",
                "failure_code": "EVENT_BUDGET_MISSING",
                "snapshot_sha256": digest(snapshot),
            }
        records = snapshot["quote_records"]
        if snapshot["expired"] or not isinstance(records, list) or not records:
            return {
                "decision": "DEFER",
                "summary": "Research event expired or source quotes unavailable",
                "failure_code": "EXPIRED_OR_NO_SOURCE",
                "snapshot_sha256": digest(snapshot),
            }
        latest = datetime.fromisoformat(records[0]["as_of"])
        if utc(now) - utc(latest) > self.max_quote_age or utc(latest) > utc(now):
            return {
                "decision": "DEFER",
                "summary": "Source quote is stale",
                "failure_code": "STALE_SOURCE",
                "snapshot_sha256": digest(snapshot),
            }
        if self.expert_coordinator is not None:
            return self.expert_coordinator(command, snapshot, now)
        try:
            binding = self.store.active_binding(str(snapshot["account_id"]), str(snapshot["decision_scope"]), now)
        except ValueError, OSError, subprocess.SubprocessError:
            binding = None
        if binding is None:
            return {
                "decision": "DEFER",
                "summary": "Qualified active Main profile unavailable",
                "failure_code": "NO_ACTIVE_MAIN_PROFILE",
                "snapshot_sha256": digest(snapshot),
            }
        profile, binding_id = binding
        started_at = datetime.now(UTC)
        result = call_main(profile, snapshot, self.transport)
        finished_at = datetime.now(UTC)
        try:
            current_binding = self.store.active_binding(
                str(snapshot["account_id"]), str(snapshot["decision_scope"]), finished_at
            )
        except ValueError, OSError, subprocess.SubprocessError:
            current_binding = None
        if current_binding != binding:
            result = {
                "decision": "DEFER",
                "summary": "Main profile activation changed during call",
                "failure_code": "PROFILE_CHANGED",
                "provider_receipt": result.get("provider_receipt"),
                "profile": result.get("profile"),
                "profile_sha256": result.get("profile_sha256"),
            }
        return {
            **result,
            "snapshot_sha256": digest(snapshot),
            "activation_binding_id": binding_id,
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
        }

    def revalidate(self, reference: StateReference, *, completed_stage: WorkflowStage, as_of: datetime) -> bool:
        if reference.kind is not ReferenceKind.SNAPSHOT:
            return False
        run_id = UUID(reference.object_id.split(":")[1])
        snapshot = self.store.artifact(run_id, ReferenceKind.SNAPSHOT)
        return snapshot is not None and digest(snapshot) == reference.sha256

    def terminal_status(self, run: AutonomyWorkflowRun) -> WorkflowRunStatus:
        artifact = self.store.artifact(run.run_id, ReferenceKind.OPPORTUNITY_SCAN)
        if artifact is None or run.reference(ReferenceKind.OPPORTUNITY_SCAN) is None:
            raise ValueError("terminal shadow result missing")
        snapshot = self.store.artifact(run.run_id, ReferenceKind.SNAPSHOT)
        if snapshot is None or artifact.get("snapshot_sha256") != digest(snapshot):
            raise ValueError("terminal shadow source mismatch")
        if artifact.get("contract_version") == "arch-003.expert-shadow.v1":
            if self.expert_coordinator is None or not self.expert_coordinator.validate_result(
                artifact, snapshot, datetime.now(UTC)
            ):
                return WorkflowRunStatus.DEFERRED
        if artifact.get("profile_sha256") is not None:
            try:
                binding = self.store.active_binding(
                    str(snapshot["account_id"]), str(snapshot["decision_scope"]), datetime.now(UTC)
                )
            except ValueError, OSError, subprocess.SubprocessError:
                binding = None
            if (
                binding is None
                or digest(binding[0].payload()) != artifact["profile_sha256"]
                or binding[1] != artifact.get("activation_binding_id")
            ):
                return WorkflowRunStatus.DEFERRED
        return WorkflowRunStatus.DEFERRED if artifact["decision"] == "DEFER" else WorkflowRunStatus.COMPLETED


def build_shadow_workflow(
    repository: PostgresAutonomyWorkflowRepository, owner: ShadowOwner
) -> AutonomyWorkflowOrchestrator:
    return AutonomyWorkflowOrchestrator(
        repository, owner, terminal_stage=WorkflowStage.OPPORTUNITY_SCAN, terminal_status=owner.terminal_status
    )
