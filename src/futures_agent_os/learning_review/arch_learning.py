"""Recoverable ARCH004 close -> review -> frozen deterministic research bridge.

Canonical orders/fills/ledger remain read-only sources. Work leases are Agent
checkpoint state; reviews, freezes and results are separate learning artifacts.
Discovery polls committed closes, so a crash after a fill needs no delivery hook.
No model or experiment is called from an execution/protection transaction.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Callable, Protocol
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, text

from futures_agent_os.shared_kernel import EntityId, canonical_sha256
from .grok_candidate_validation import assess_linked_experiment, hydrate_experiment, validation_binding
from .memory_curator import MemoryCurator
from .post_trade_reviewer import PostTradeReviewer, Reflection, ReviewQuality


def normalized(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, sort_keys=True))


def digest(value: Any) -> str:
    def freeze(item: Any) -> Any:
        if isinstance(item, list):
            return tuple(freeze(v) for v in item)
        if isinstance(item, dict):
            return {k: freeze(v) for k, v in item.items()}
        return item

    return canonical_sha256(freeze(normalized(value)))


class ExperimentBackend(Protocol):
    """Trusted registered research composition; prepare never executes tools."""

    def prepare(self, source: dict[str, Any]) -> dict[str, Any]: ...
    def run(self, frozen: dict[str, Any]) -> dict[str, Any]: ...


def _row(connection: Connection, query: str, **parameters: Any) -> dict[str, Any] | None:
    result = connection.execute(text(query), parameters).mappings().one_or_none()
    return None if result is None else dict(result)


def episode_source(connection: Connection, episode_key: str) -> dict[str, Any]:
    """Rebuild a single fully closed canonical lot, including all partial exits."""
    lot_id = UUID(episode_key)
    entries = (
        connection.execute(
            text("""SELECT f.*,o.request_key,o.plan_id,o.account_id,
        o.multiplier,o.stop_price,o.approved_loss_cap,o.rule_version AS order_rule_version
        FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id)
        WHERE o.source_ref<>'local-simulation:protection'
        AND EXISTS(SELECT 1 FROM fao.arch_trade_intent i WHERE i.order_id=o.order_id AND i.outcome='RESOLVED')
        ORDER BY f.filled_at,f.fill_id""")
        )
        .mappings()
        .all()
    )
    entry = next(
        (
            dict(f)
            for f in entries
            if EntityId.deterministic("position_lot", str(EntityId("fill", f["fill_id"]))).value == lot_id
        ),
        None,
    )
    if entry is None:
        raise ValueError("ENTRY_FILL_MISSING")
    if connection.execute(
        text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_lot WHERE lot_id=:id)"), {"id": lot_id}
    ).scalar_one():
        raise ValueError("POSITION_STILL_OPEN")
    exits = [
        dict(f)
        for f in connection.execute(
            text("""SELECT f.*,o.request_key,o.plan_id
        FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id)
        WHERE o.request_key LIKE :key AND o.source_ref='local-simulation:protection'
        ORDER BY f.filled_at,f.fill_id"""),
            {"key": f"protection:{lot_id}:%"},
        ).mappings()
    ]
    if not exits or sum((f["quantity"] for f in exits), Decimal(0)) != entry["quantity"]:
        raise ValueError("EXIT_QUANTITY_INCOMPLETE")
    if any(f["plan_id"] != entry["plan_id"] or f["instrument"] != entry["instrument"] for f in exits):
        raise ValueError("EXIT_LINEAGE_MISMATCH")
    intent = _row(
        connection,
        """SELECT * FROM fao.arch_trade_intent WHERE order_id=:id
        AND outcome='RESOLVED' ORDER BY recorded_at,request_key LIMIT 1""",
        id=entry["order_id"],
    )
    assert intent is not None
    fills = [entry, *exits]
    ledger = [
        dict(item)
        for item in connection.execute(
            text("""SELECT * FROM fao.grok_simulation_ledger
        WHERE fill_id=ANY(:ids) ORDER BY recorded_at,entry_id"""),
            {"ids": [f["fill_id"] for f in fills]},
        ).mappings()
    ]
    for fill in fills:
        facts = [r for r in ledger if r["fill_id"] == fill["fill_id"]]
        fees = [r["amount"] for r in facts if r["entry_type"] == "FEE"]
        pnl = [r["amount"] for r in facts if r["entry_type"] == "REALIZED_PNL"]
        expected_pnl = Decimal(0)
        if fill in exits:
            sign = Decimal(1) if entry["direction"] == "LONG" else Decimal(-1)
            expected_pnl = (fill["price"] - entry["price"]) * fill["quantity"] * entry["multiplier"] * sign
        if fees != [-fill["fee"]] or pnl != ([expected_pnl] if expected_pnl else []):
            raise ValueError("LEDGER_SOURCE_INCOMPLETE_OR_DIFFERENT")
    refs = [f"decision:arch-intent:{intent['request_key']}"]
    refs += [f"execution:fill:{f['fill_id']}" for f in fills]
    refs += [f"accounting:ledger:{r['entry_id']}" for r in ledger]
    markets = [
        dict(item)
        for item in connection.execute(
            text("""SELECT snapshot_id,snapshot_sha256,
        observation_sha256,source_ref,event_time,available_time,status,processed_at
        FROM fao.grok_simulation_market_event WHERE snapshot_id=ANY(:ids) ORDER BY snapshot_id"""),
            {"ids": list({f["snapshot_id"] for f in fills})},
        ).mappings()
    ]
    if len(markets) != len({f["snapshot_id"] for f in fills}) or any(m["status"] != "CONSUMED" for m in markets):
        raise ValueError("MARKET_SOURCE_INCOMPLETE")
    refs += [f"market:snapshot:{m['snapshot_sha256']}" for m in markets]
    return normalized(
        {
            "episode_key": episode_key,
            "account_id": entry["account_id"],
            "instrument": entry["instrument"],
            "strategy_ref": intent["requested"]["plan"]["strategy_ref"],
            "plan_version": intent["requested"]["plan"]["version"],
            "intent": intent,
            "entry": entry,
            "exits": exits,
            "ledger": ledger,
            "markets": markets,
            "source_refs": refs,
            "closed_at": max(f["filled_at"] for f in exits),
            "realized_pnl": str(sum((r["amount"] for r in ledger if r["entry_type"] == "REALIZED_PNL"), Decimal(0))),
            "fees": str(-sum((r["amount"] for r in ledger if r["entry_type"] == "FEE"), Decimal(0))),
        }
    )


def validate_freeze(frozen: dict[str, Any], source: dict[str, Any]) -> None:
    from futures_agent_os.research_experiment.mvp_r_003 import HypothesisSpec, ExecutableExperimentPlan

    hypothesis = HypothesisSpec.hydrate(frozen["hypothesis"])
    plan = ExecutableExperimentPlan.hydrate(frozen["plan"])
    binding = frozen["binding"]
    required = {"hypothesis_ref", "strategy_ref", "strategy_version", "scope", "horizon"}
    if (
        set(binding) != required
        or binding["hypothesis_ref"] != hypothesis.identity
        or binding["strategy_ref"] != source["strategy_ref"]
        or not isinstance(binding["strategy_version"], str)
        or not binding["strategy_version"].strip()
        or set(binding["scope"]) != {"instrument", "decision_scope"}
        or binding["scope"]["instrument"] != source["instrument"]
        or not binding["scope"]["decision_scope"]
        or not binding["horizon"]
        or plan.hypothesis_ref != hypothesis.identity
        or plan.dataset_ref != "dataset://" + frozen["dataset_manifest_sha256"]
        or frozen["tradable"] is not False
        or frozen["promotion_allowed"] is not False
    ):
        raise ValueError("FROZEN_APPLICABILITY_OR_PLAN_MISMATCH")


class LearningWorker:
    def __init__(
        self,
        engine: Engine,
        backend: ExperimentBackend,
        *,
        worker_id: str | None = None,
        lease_seconds: int = 300,
        retry_seconds: int = 30,
        clock: Callable[[], datetime] | None = None,
        installed_config: tuple[str, str, str] | None = None,
    ) -> None:
        if not engine.url.database or not engine.url.database.startswith(
            ("fao_arch005_shadow_", "fao_arch006_shadow_", "fao_arch007_shadow_")
        ):
            if installed_config is None:
                raise ValueError("learning requires isolated DB or exact installed internal producer config")
            from futures_agent_os.decision.producer_fence import require_installed_config

            with engine.connect() as c:
                require_installed_config(c, *installed_config)
        if lease_seconds < 1 or retry_seconds < 1:
            raise ValueError("lease/retry must be positive")
        self.engine, self.backend = engine, backend
        self.worker_id = worker_id or str(uuid4())
        self.lease_seconds, self.retry_seconds = lease_seconds, retry_seconds
        self.clock = clock or (lambda: datetime.now(UTC))

    def discover(self, *, limit: int = 128) -> int:
        """Durable source scan is the outbox: no fill can be lost in a hook gap."""
        now = self.clock()
        with self.engine.begin() as c:
            rows = (
                c.execute(
                    text("""SELECT DISTINCT split_part(o.request_key,':',2) AS episode_key
                FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id)
                WHERE o.source_ref='local-simulation:protection'
                AND EXISTS(SELECT 1 FROM fao.arch_trade_intent i JOIN fao.grok_simulation_order e
                    ON e.order_id=i.order_id WHERE e.plan_id=o.plan_id AND i.outcome='RESOLVED')
                AND NOT EXISTS(SELECT 1 FROM agent_shadow.learning_work w
                    WHERE w.episode_key=split_part(o.request_key,':',2))
                ORDER BY episode_key LIMIT :limit"""),
                    {"limit": limit},
                )
                .scalars()
                .all()
            )
            for key in rows:
                c.execute(
                    text("""INSERT INTO agent_shadow.learning_work(episode_key,available_at,updated_at)
                    VALUES(:key,:now,:now) ON CONFLICT DO NOTHING"""),
                    {"key": key, "now": now},
                )
            return len(rows)

    def _claim(self) -> dict[str, Any] | None:
        now = self.clock()
        with self.engine.begin() as c:
            return _row(
                c,
                """UPDATE agent_shadow.learning_work SET lease_owner=:owner,
                generation=generation+1,attempts=attempts+1,lease_until=:until,updated_at=:now
                WHERE episode_key=(SELECT episode_key FROM agent_shadow.learning_work
                    WHERE phase<>'COMPLETE' AND available_at<=:now
                    AND (lease_until IS NULL OR lease_until<=:now)
                    ORDER BY available_at,episode_key FOR UPDATE SKIP LOCKED LIMIT 1)
                RETURNING *""",
                owner=self.worker_id,
                now=now,
                until=now + timedelta(seconds=self.lease_seconds),
            )

    def step(self) -> dict[str, Any] | None:
        self.discover()
        work = self._claim()
        if work is None:
            return None
        key, phase = work["episode_key"], work["phase"]
        try:
            with self.engine.connect() as c:
                if phase == "REVIEW":
                    source = episode_source(c, key)
                    value = self._review(source)
                else:
                    episode = _row(c, "SELECT * FROM fao.arch_learning_episode WHERE episode_key=:key", key=key)
                    assert episode is not None
                    source = episode["source"]
                    frozen_row = _row(c, "SELECT * FROM fao.arch_learning_freeze WHERE episode_key=:key", key=key)
            # prepare/run are outside every SQL transaction and account lock.
            if phase == "FREEZE":
                value = normalized(self.backend.prepare(source))
                validate_freeze(value, source)
            elif phase == "EXPERIMENT":
                assert frozen_row is not None and episode is not None
                frozen = frozen_row["frozen"]
                value = normalized(self.backend.run(frozen))
                hypothesis, plan, result, _ = hydrate_experiment(value)
                if (
                    value["hypothesis"] != frozen["hypothesis"]
                    or value["plan"] != frozen["plan"]
                    or value["dataset_manifest_sha256"] != frozen["dataset_manifest_sha256"]
                    or value["instrument"] != frozen["research_instrument"]
                    or value["research_episode_id"] != frozen["research_episode_id"]
                    or not result.complete
                    or any(run.status != "SUCCESS" for run in result.tool_runs)
                    or any(value.get(key) != frozen.get(key) for key in ("criterion_policy", "verdict_scope"))
                ):
                    raise ValueError("RESULT_DIFFERS_FROM_FROZEN_DESIGN_OR_INCOMPLETE")
                value = {"experiment": value, "assessment": self._assess(episode, frozen, value)}
            self._commit(work, source, value)
            return {"episode_key": key, "phase": phase, "status": "COMMITTED"}
        except Exception as error:
            # Errors are operational state only. Neither source facts nor prior
            # committed learning artifacts are rolled back or overwritten.
            now = self.clock()
            with self.engine.begin() as c:
                c.execute(
                    text("""UPDATE agent_shadow.learning_work SET last_error=:error,
                    lease_owner=NULL,lease_until=NULL,available_at=:retry,updated_at=:now
                    WHERE episode_key=:key AND generation=:generation AND lease_owner=:owner"""),
                    {
                        "key": key,
                        "generation": work["generation"],
                        "owner": self.worker_id,
                        "error": type(error).__name__ + ":" + str(error)[:300],
                        "now": now,
                        "retry": now + timedelta(seconds=self.retry_seconds),
                    },
                )
            return {"episode_key": key, "phase": phase, "status": "RETRY", "error": type(error).__name__}

    @staticmethod
    def _review(source: dict[str, Any]) -> dict[str, Any]:
        reviewer = PostTradeReviewer()
        review = reviewer.review_episode(
            episode_id=source["episode_key"],
            closed=True,
            process_quality=ReviewQuality.UNKNOWN,
            outcome_quality=ReviewQuality.UNKNOWN,
            execution_quality=ReviewQuality.UNKNOWN,
            source_event_refs=tuple(source["source_refs"]),
            findings=(
                "Canonical lot fully closed; ledger realized PnL="
                + source["realized_pnl"]
                + "; fees="
                + source["fees"],
            ),
            verifiable_cause_hypotheses=(
                "Registered hypothesis requires independent deterministic research validation",
            ),
        )
        reflection = reviewer.reflect(
            review=review,
            observation="One closed episode cannot establish strategy effectiveness or causal attribution",
            lesson_candidate="Evaluate the registered hypothesis within its frozen applicability only",
        )
        return normalized({"review": asdict(review), "reflection": asdict(reflection)})

    @staticmethod
    def _assess(episode: dict[str, Any], frozen: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        reflection = Reflection(
            **{**episode["reflection"], "evidence_refs": tuple(episode["reflection"]["evidence_refs"])}
        )
        candidate = MemoryCurator().curate(
            reflection,
            candidate_id="arch-candidate:" + episode["episode_key"],
            evidence_requirements=("independent PIT five-tool experiment",),
            scope=(json.dumps(frozen["binding"], sort_keys=True),),
            confidence=Decimal("0"),
            expiry_policy="Revalidate when hypothesis, strategy version, scope, horizon or dataset changes",
            validation_plan=json.dumps(validation_binding(payload), sort_keys=True),
        )
        assessment = assess_linked_experiment(candidate, payload, payload["content_sha256"], datetime.now(UTC))
        from futures_agent_os.research_experiment.v4_012_013 import GovernanceAgent

        required_refs = (
            "episode:" + episode["episode_key"],
            "review:" + digest(episode["review"]),
            "freeze:" + digest(frozen),
            "experiment:" + payload["content_sha256"],
            assessment.validation.validation_id,
        )
        proposal = GovernanceAgent().inspect(
            frozen["binding"]["hypothesis_ref"],
            required_refs + assessment.source_refs,
            required_refs,
            "REJECT_APPLICABLE_RESEARCH_CANDIDATE"
            if assessment.verdict == "REJECT"
            else "REQUEST_MORE_GOVERNED_EVALUATION",
        )
        return normalized(
            {
                "candidate_sha256": candidate.content_sha256,
                "candidate": asdict(candidate),
                "validation": asdict(assessment.validation),
                "verdict": assessment.verdict,
                "reason_codes": assessment.reason_codes,
                "governance": {
                    "proposal": asdict(proposal),
                    "recommendation": "RESEARCH_ONLY_NO_ACTIVATION",
                    "activation_allowed": False,
                    "default_memory_changed": False,
                    "strategy_changed": False,
                    "prompt_changed": False,
                    "model_changed": False,
                },
            }
        )

    def _commit(self, work: dict[str, Any], source: dict[str, Any], value: dict[str, Any]) -> None:
        now, key, phase = self.clock(), work["episode_key"], work["phase"]
        with self.engine.begin() as c:
            current = _row(c, "SELECT * FROM agent_shadow.learning_work WHERE episode_key=:key FOR UPDATE", key=key)
            if (
                current is None
                or current["generation"] != work["generation"]
                or current["lease_owner"] != self.worker_id
                or current["lease_until"] <= now
            ):
                raise ValueError("STALE_LEARNING_LEASE")
            common = {"key": key, "now": now}
            if phase == "REVIEW":
                c.execute(
                    text("""INSERT INTO fao.arch_learning_episode
                    VALUES(:key,:account,:instrument,CAST(:source AS jsonb),:sha,CAST(:review AS jsonb),
                           CAST(:reflection AS jsonb),:now)"""),
                    {
                        **common,
                        "account": source["account_id"],
                        "instrument": source["instrument"],
                        "source": json.dumps(source),
                        "sha": digest(source),
                        "review": json.dumps(value["review"]),
                        "reflection": json.dumps(value["reflection"]),
                    },
                )
                next_phase = "FREEZE"
            elif phase == "FREEZE":
                c.execute(
                    text("INSERT INTO fao.arch_learning_freeze VALUES(:key,CAST(:frozen AS jsonb),:sha,:now)"),
                    {**common, "frozen": json.dumps(value), "sha": digest(value)},
                )
                next_phase = "EXPERIMENT"
            else:
                payload = value["experiment"]
                c.execute(
                    text("""INSERT INTO fao.arch_learning_result
                    VALUES(:key,:ref,CAST(:payload AS jsonb),CAST(:assessment AS jsonb),:now)"""),
                    {
                        **common,
                        "ref": "arch-learning-result:"
                        + digest({"episode": key, "experiment": payload["content_sha256"]}),
                        "payload": json.dumps(payload),
                        "assessment": json.dumps(value["assessment"]),
                    },
                )
                next_phase = "COMPLETE"
            c.execute(
                text("""UPDATE agent_shadow.learning_work SET phase=:phase,last_error=NULL,
                lease_owner=NULL,lease_until=NULL,available_at=:now,updated_at=:now WHERE episode_key=:key"""),
                {**common, "phase": next_phase},
            )


def read_learning_inputs(
    connection: Connection, *, account_id: str, instrument: str, as_of: datetime
) -> list[dict[str, Any]]:
    """PIT research input, never authority or globally applicable negative memory."""
    if connection.execute(text("SELECT to_regclass('fao.arch_learning_result')")).scalar_one() is None:
        return []
    account_uuid = UUID(account_id.removeprefix("simulation_account_"))
    rows = (
        connection.execute(
            text("""SELECT r.*,f.frozen,f.frozen_sha256,e.source,count(*) OVER() AS total_available
        FROM fao.arch_learning_result r JOIN fao.arch_learning_freeze f USING(episode_key)
        JOIN fao.arch_learning_episode e USING(episode_key)
        WHERE e.account_id=:account AND e.instrument=:instrument AND r.recorded_at<=:as_of
        ORDER BY r.recorded_at DESC,r.result_ref DESC LIMIT 100"""),
            {"account": account_uuid, "instrument": instrument, "as_of": as_of},
        )
        .mappings()
        .all()
    )
    return [
        {
            "result_ref": r["result_ref"],
            "verdict": r["assessment"]["verdict"],
            "binding": r["frozen"]["binding"],
            "governance": r["assessment"]["governance"],
            "recorded_at": r["recorded_at"].isoformat(),
            "source_episode_key": r["episode_key"],
            "frozen_sha256": r["frozen_sha256"],
            "experiment_sha256": r["payload"]["content_sha256"],
            "limitations": r["payload"]["result"]["limitations"],
            "source_refs": r["source"]["source_refs"],
            "implementation_kind": "DETERMINISTIC_GROK006_FIVE_TOOL_REPLAY",
            "review_implementation_kind": "DETERMINISTIC_SOURCE_FACT_REVIEW",
            "selection_total_count": int(r["total_available"]),
            **{key: r["payload"][key] for key in ("criterion_policy", "verdict_scope") if key in r["payload"]},
        }
        for r in reversed(rows)
    ]
