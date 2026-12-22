"""ARCH007 same-process internal research/complete-plan/owner composition.

Run this scheduler on its own thread. The existing SimulationRuntime capture
thread exclusively continues quote consumption and deterministic protection.
No model call holds a business lock. Every owner call repeats producer fencing.
"""

from __future__ import annotations
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Any, Callable, Mapping
from uuid import uuid4
from sqlalchemy import Engine, text
from futures_agent_os.agent_orchestration.arch_shadow import (
    ShadowOwner,
    ShadowStore,
    SourceQuoteReader,
    build_shadow_workflow,
    due_calendar_events,
    EventCooldownSuppressed,
    digest,
)
from futures_agent_os.agent_orchestration.arch_experts import (
    ExpertRegistry,
    ExpertShadowCoordinator,
    PostgresExpertJournal,
)
from futures_agent_os.agent_orchestration.arch_shadow_events import SourceEventReader
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseCoordinator
from futures_agent_os.agent_orchestration.v3_durable import (
    PostgresAutonomyWorkflowRepository,
    StageCommand,
    TriggerOrigin,
)
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.decision.producer_fence import (
    binding_for_strategy,
    INTERNAL_PRODUCER,
    normalized,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from .simulation_watch_window import new_open_allowed, validate_new_open_watch_window
from futures_agent_os.adapters.arch_plan_runtime import CanonicalPlanRuntime


class InternalOwner(ShadowOwner):
    def __init__(
        self,
        *args: Any,
        plan_owner: CanonicalPlanRuntime,
        full_phase: FullPhaseCoordinator,
        account_id: EntityId,
        decision_scope: str,
        strategy_ref: str,
        new_open_watch_window: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.plan_owner, self.full_phase = plan_owner, full_phase
        self.account_id, self.decision_scope, self.strategy_ref = account_id, decision_scope, strategy_ref
        self.new_open_watch_window = validate_new_open_watch_window(new_open_watch_window)

    def _decide(self, command: StageCommand, snapshot: Mapping[str, object], now: datetime) -> dict[str, object]:
        if snapshot.get("review_only") is True:
            coordinator = self.expert_coordinator
            if not isinstance(coordinator, ExpertShadowCoordinator):
                raise ValueError("post-trade work requires the installed Main coordinator")
            return coordinator.review(command, snapshot, now)
        if not new_open_allowed(self.new_open_watch_window, now):
            return {
                "decision": "DEFER",
                "summary": "Operator new-opening observation hours are closed; protection continues",
                "failure_code": "OPERATOR_NEW_OPEN_WATCH_WINDOW_CLOSED",
                "snapshot_sha256": digest(snapshot),
            }
        # Freeze the lease generation BEFORE any provider call; never refresh a
        # completed model proposal into a newer producer generation.
        with self.plan_owner.engine.connect() as c:
            binding = binding_for_strategy(c, self.account_id.value, self.strategy_ref)
            # Claim and generation timestamp must come from one SQL row/version.
            claim = (
                None
                if binding is None
                else {
                    key: str(binding[key]) if key == "account_id" else binding[key]
                    for key in ("account_id", "decision_scope", "producer_id", "config_version", "generation")
                }
            )
        if (
            binding is None
            or binding["producer_id"] != INTERNAL_PRODUCER
            or binding["state"] not in {"ACTIVE", "SHADOW", "PAUSED_NEW_OPEN"}
        ):
            return {
                "decision": "DEFER",
                "summary": "Internal producer unavailable or NEW_OPEN paused",
                "failure_code": "PRODUCER_NOT_ACTIVE",
                "snapshot_sha256": digest(snapshot),
            }
        if (
            not datetime.fromisoformat(str(snapshot["phase_start"]))
            <= now
            < datetime.fromisoformat(str(snapshot["phase_end"]))
        ):
            return {
                "decision": "DEFER",
                "summary": "Research continuous phase ended before recovery",
                "failure_code": "RESEARCH_PHASE_CLOSED",
                "snapshot_sha256": digest(snapshot),
            }
        journal = PostgresExpertJournal(self.plan_owner.engine, command, now + timedelta(seconds=590))
        pin_key = "arch007:producer-claim"
        pin_request = digest({"run_id": str(command.run_id), "contract": "arch007-producer-pin/1"})
        frozen = journal.get(pin_key, pin_request)
        with self.plan_owner.engine.connect() as c:
            created = c.execute(
                text("SELECT created_at FROM agent_checkpoint.v3_autonomy_workflow_run WHERE run_id=:run"),
                {"run": command.run_id},
            ).scalar_one()
        if (frozen is not None and frozen["producer_claim"] != claim) or (
            frozen is None and created < binding["updated_at"]
        ):
            return {
                "decision": "DEFER",
                "summary": "Research run belongs to an earlier producer generation",
                "failure_code": "RESEARCH_PRODUCER_FENCED",
                "snapshot_sha256": digest(snapshot),
                "producer_claim": None if frozen is None else frozen["producer_claim"],
            }
        if frozen is None:
            journal.put(
                pin_key, pin_request, {"implementation_kind": "DETERMINISTIC_PRODUCER_FENCE", "producer_claim": claim}
            )
        candidate = super()._decide(command, snapshot, now)
        result: dict[str, Any] = {"outcome": "DEFER", "reason": "FULL_PLAN_PHASE_REQUIRED"}
        if candidate.get("candidate_ready") is True:
            if self.full_phase.ready(
                account_id=str(self.account_id),
                decision_scope=self.decision_scope,
                strategy_ref=self.strategy_ref,
                now=datetime.now(UTC),
            ):
                phase = self.full_phase.run(
                    run_id=command.run_id,
                    snapshot=dict(snapshot),
                    candidate=candidate,
                    account_id=self.account_id,
                    strategy_ref=self.strategy_ref,
                    decision_scope=self.decision_scope,
                    now=datetime.now(UTC),
                )
                result = {
                    "outcome": phase["decision"],
                    "reason": phase["reason"],
                    "trace_refs": phase.get("trace_refs", []),
                    "profile_versions_hash": phase.get("profile_versions_hash"),
                }
                if phase["decision"] == "FULL_PLAN" and phase.get("intent") is not None:
                    if binding["state"] == "PAUSED_NEW_OPEN":
                        result.update(
                            outcome="DEFER",
                            reason="PRODUCER_NEW_OPEN_PAUSED",
                            intent=phase["intent"],
                            producer_claim=claim,
                        )
                    elif binding["state"] == "SHADOW":
                        result.update(outcome="SHADOW_COMPARE", intent=phase["intent"], producer_claim=claim)
                    elif not new_open_allowed(self.new_open_watch_window, datetime.now(UTC)):
                        result.update(outcome="DEFER", reason="OPERATOR_NEW_OPEN_WATCH_WINDOW_CLOSED")
                    else:
                        result = self.plan_owner.submit(
                            "arch007:" + str(command.run_id),
                            FullTradeIntent.hydrate(phase["intent"]),
                            now=RecordedAt.from_datetime(datetime.now(UTC)),
                            producer_claim=claim,
                            workflow_fence={
                                "run_id": command.run_id,
                                "lease_owner": command.lease_owner,
                                "fencing_token": command.fencing_token,
                            },
                        )
            else:
                result = {"outcome": "DEFER", "reason": "FULL_PHASE_EXACT_QUALIFICATION_NOT_ACTIVE"}
        # Research decision remains its original truthful result. Full execution
        # truth is the separate canonical intent/order/fill/ledger chain.
        return {
            **candidate,
            "research_result": candidate,
            "summary": "Internal simulation owner "
            + str(result.get("outcome"))
            + ": "
            + str(result.get("reason"))
            + "; intent=arch-intent:arch007:"
            + str(command.run_id)
            + "; order="
            + str(result.get("order_id")),
            "internal_runtime": normalized(result),
            "producer_claim": claim,
        }


class InternalScheduler:
    """Calendar-pinned, bounded worker; outages never stop capture/protection."""

    screened_schedule_delay_seconds = 0

    def __init__(
        self,
        engine: Engine,
        *,
        plan_owner: CanonicalPlanRuntime,
        transport: Callable[[Mapping[str, object]], Mapping[str, object]],
        expert_registry: Path,
        full_phase_registry: Path,
        execution_policy: dict[str, object],
        calendar_path: Path,
        calendar_sha256: str,
        account_id: EntityId,
        decision_scope: str,
        strategy_ref: str,
        instrument: str,
        owner_projection: Callable[[Any, Any, datetime], dict[str, object]] | None = None,
        research_projection: Callable[[Any, Any, datetime], dict[str, object]] | None = None,
        market_projection: Callable[[Any, Any, datetime], dict[str, object]] | None = None,
        calendar_events: Callable[[datetime], tuple[Any, ...]] | None = None,
        first_schedule_delay_seconds: int = 0,
        new_open_watch_window: str | None = None,
    ) -> None:
        if type(first_schedule_delay_seconds) is not int or first_schedule_delay_seconds < 0:
            raise ValueError("FIRST_SCHEDULE_DELAY_MUST_BE_NONNEGATIVE_INTEGER")
        self.first_schedule_delay_seconds = first_schedule_delay_seconds
        from . import bar_review

        self.screened_schedule_delay_seconds = (
            bar_review.OBSERVATION_SECONDS if bar_review.enabled(execution_policy) else 0
        )
        self.engine = engine
        self.calendar_path, self.calendar_sha256 = calendar_path, calendar_sha256
        self.calendar_events = calendar_events
        self.account_id, self.decision_scope, self.instrument = account_id, decision_scope, instrument
        self.repo = PostgresAutonomyWorkflowRepository(engine)
        self.store = ShadowStore(engine)
        self.owner = InternalOwner(
            self.repo,
            self.store,
            SourceQuoteReader(
                engine,
                owner_projection=owner_projection,
                research_projection=research_projection,
                market_projection=market_projection,
            ),
            transport,
            expert_coordinator=ExpertShadowCoordinator(
                ExpertRegistry(expert_registry), transport, engine, execution_policy
            ),
            plan_owner=plan_owner,
            full_phase=FullPhaseCoordinator(engine, full_phase_registry, transport, execution_policy=execution_policy),
            account_id=account_id,
            decision_scope=decision_scope,
            strategy_ref=strategy_ref,
            new_open_watch_window=new_open_watch_window,
        )
        self.workflow = build_shadow_workflow(self.repo, self.owner)
        self.worker = "arch007:" + str(uuid4())
        self.source_events = SourceEventReader(engine)
        self.last_error: str | None = None
        self.thread: Thread | None = None

    def _schedule_ready(self, event, now: datetime) -> bool:
        # Delay enqueue only. Keep the original calendar identity and the
        # separate first-slot warmup. Never delay source reads or recovery.
        due = event.scheduled_for.astimezone(UTC)
        warmup = self.first_schedule_delay_seconds if due == event.phase_start.astimezone(UTC) else 0
        delay = max(warmup, self.screened_schedule_delay_seconds)
        return not delay or now >= due + timedelta(seconds=delay)

    def tick(self, now: datetime) -> list[str]:
        # Ingress is bounded and captured before any slow model/recovery call.
        # A heartbeat with no new owner source never creates another LLM run.
        events = (
            self.calendar_events(now)
            if self.calendar_events is not None
            else due_calendar_events(
                self.calendar_path,
                self.calendar_sha256,
                account_id=str(self.account_id),
                decision_scope=self.decision_scope,
                instrument=self.instrument,
                now=now,
            )
        )
        queued = []
        from futures_agent_os.learning_review.live_trade_reviews import read_live_trade_reviews

        with self.engine.connect() as connection:
            reviews = read_live_trade_reviews(
                connection,
                account_id=str(self.account_id),
                instrument=self.instrument,
                decision_scope=self.decision_scope,
                as_of=now,
            )
        if reviews:
            refs = [str(item["review_ref"]) for item in reviews]
            payload = {
                "work_kind": "POST_TRADE_REVIEW",
                "account_id": str(self.account_id),
                "decision_scope": self.decision_scope,
                "instrument": self.instrument,
                "review_refs": refs,
                "scheduled_for": now.isoformat(),
            }
            key = "arch002:post-trade:" + digest(
                {
                    "account": str(self.account_id),
                    "scope": self.decision_scope,
                    "instrument": self.instrument,
                    "review_refs": refs,
                }
            )
            if not self.store.trigger_exists(TriggerOrigin.ACCOUNT, key):
                queued.append(self.workflow.trigger(TriggerOrigin.ACCOUNT, key, payload).run_id)
        current = [
            event for event in events if event.phase_start.astimezone(UTC) <= now < event.phase_end.astimezone(UTC)
        ]
        if current:
            base = current[-1]
            exchange, contract = self.instrument.split(".", 1)
            variety = "".join(ch for ch in contract if ch.isalpha())
            variety = variety.upper() if exchange in {"CZCE", "CFFEX"} else variety.lower()
            for source in self.source_events.recent(
                instrument=self.instrument,
                account_id=str(self.account_id.value),
                now=now,
                system_symbol="KQ.m@" + exchange + "." + variety,
            ):
                if not base.phase_start.astimezone(UTC) <= source.observed_at < base.phase_end.astimezone(UTC):
                    continue
                try:
                    run = self.store.enqueue_source_event(
                        self.repo,
                        origin=source.origin,
                        key=source.key(base),
                        payload=source.payload(base),
                        cooldown_key=source.cooldown_key(base),
                        source_event_ref=source.source_ref,
                    )
                except EventCooldownSuppressed:
                    continue
                queued.append(run.run_id)
        # Keep the phase base available to source events. Warmup delays only
        # new first-slot SCHEDULE enqueue; existing recovery/finalization proceeds.
        queued.extend(
            self.workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload()).run_id
            for event in events
            if self._schedule_ready(event, now)
        )
        for run_id in self.store.pending_finalizations(
            account_id=str(self.account_id), decision_scope=self.decision_scope, instrument=self.instrument
        ):
            self.store.finalize(self.repo.load(run_id))
        queued.extend(
            self.store.recoverable_runs(
                account_id=str(self.account_id), decision_scope=self.decision_scope, instrument=self.instrument
            )
        )
        results = []
        for run_id in dict.fromkeys(queued):
            if self.repo.trigger_payload(run_id).get("instrument") != self.instrument:
                continue
            run = self.repo.load(run_id)
            if run.status.value not in {"COMPLETED", "DEFERRED"}:
                try:
                    run = self.workflow.run(run_id, self.worker, lease_seconds=600)
                except RuntimeError:
                    continue  # another valid workflow lease owns it
            if run.status.value in {"COMPLETED", "DEFERRED"}:
                self.store.finalize(run)
            results.append(str(run.run_id))
        return results

    def start(self, stop: Event) -> None:
        if self.thread is not None:
            raise ValueError("internal scheduler already started")

        def work() -> None:
            while not stop.is_set():
                try:
                    self.tick(datetime.now(UTC))
                    self.last_error = None
                except Exception as error:
                    self.last_error = type(error).__name__ + ":" + str(error)[:300]
                stop.wait(5)

        self.thread = Thread(target=work, name="arch007-internal-research", daemon=True)
        self.thread.start()
