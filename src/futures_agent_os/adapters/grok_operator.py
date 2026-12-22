"""Versioned local operator port; only the service processor owns business writes.

The CLI uses ``OperatorPort`` with ``fao_runtime`` grants. ``OperatorProcessor``
must run in the single simulation service with business-owner grants. Agent
JSON is a proposal or command intent, never an account, policy, or market fact.
"""

from __future__ import annotations

import json
import re
from uuid import UUID
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import Connection, text

from futures_agent_os.accounting_settlement.persistent_simulation import (
    ContinuousSimulationConfig,
    PersistentSimulation,
)
from futures_agent_os.adapters.grok_operations import (
    EARLIER_READY_REVIEW_SQL,
    REPORT_KINDS_SQL,
    claimable_order_sql,
    preview_report,
    publish_daily_reports,
    routine_projection,
    service_guard,
    stored_report,
)
from futures_agent_os.adapters.grok_weekly_comparison import publish_weekly_reports, stored_weekly_report
from futures_agent_os.adapters.grok_quote_history import QuoteHistoryError, quote_history
from futures_agent_os.adapters.tqsdk_owner_gate import GROK_SIM_STRATEGY_VERSION
from futures_agent_os.adapters.tqsdk_strategy_agent import snapshot_artifact_ref
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError, _identity
from futures_agent_os.agent_orchestration import StrategyAgentResult
from futures_agent_os.agent_orchestration.strategy_agent import (
    ProtectionIntent,
    StrategyCandidate,
    StrategyDecision,
    TradePlanDraft,
)
from futures_agent_os.decision import Fill
from futures_agent_os.learning_review.memory_curator import MemoryCurator
from futures_agent_os.learning_review.memory_curator import LessonCandidate
from futures_agent_os.learning_review.grok_candidate_validation import assess_linked_experiment, registered_baseline_ref
from futures_agent_os.learning_review.post_trade_reviewer import PostTradeReviewer, Reflection, ReviewQuality
from futures_agent_os.learning_review.projection_contracts import SourceEvent, TradeEpisode
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.reference_market_data import DataQualityLevel, MarketSnapshot, SnapshotPurpose
from futures_agent_os.shared_kernel import EntityId, RecordedAt, canonical_sha256

PROTOCOL_VERSION = "grok-operator-v1"
_REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_POSITIVE_DECIMAL = re.compile(r"^(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)$")
_MUTATIONS = frozenset(
    {
        "market.resolve-source-replacement",
        "account.init",
        "pause",
        "resume",
        "proposal.submit",
        "review.submit",
        "feedback.submit",
        "lesson.validate",
        "strategy.upgrade.propose",
        "tasks.claim",
        "tasks.complete",
        "tasks.fail",
        "routine.checkin",
    }
)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_WORK_KINDS = (None, "RESEARCH_CONTEXT", "TRADE_REVIEW", "DAILY_REPORT", "STRATEGY_COMPARISON")


class OperatorError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _response(
    request_id: str | None, status: str, result: Mapping[str, Any] | None = None, error_code: str | None = None
) -> dict[str, Any]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "request_id": request_id,
        "status": status,
        "result": dict(result or {}),
        "error_code": error_code,
    }


def _json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _validate_json(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise OperatorError("INVALID_INPUT", "input must be a JSON object")
    try:
        _json(value)
    except (TypeError, ValueError) as exc:
        raise OperatorError("INVALID_INPUT", "input must contain only finite JSON values") from exc
    return value


def _freeze_json(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    if isinstance(value, dict):
        return {key: _freeze_json(item) for key, item in value.items()}
    return value


def _entity(value: object, namespace: str, code: str) -> EntityId:
    try:
        if not isinstance(value, str):
            raise ValueError("ID must be a string")
        identifier = EntityId.parse(value)
        if identifier.namespace != namespace:
            raise ValueError("wrong namespace")
        return identifier
    except (ValueError, TypeError) as exc:
        raise OperatorError(code, f"expected a canonical {namespace} ID") from exc


def _source_fact(
    episode_id: EntityId,
    kind: str,
    context: str,
    event_type: str,
    source_ref: str,
    occurred_at: datetime,
    available_at: datetime,
    payload: dict[str, Any],
) -> tuple[SourceEvent, dict[str, Any]]:
    event_id = EntityId.deterministic("source_event", f"{episode_id}:{source_ref}")
    digest = canonical_sha256(payload)
    source = SourceEvent(
        event_id,
        context,
        1,
        event_type,
        RecordedAt.from_datetime(occurred_at),
        RecordedAt.from_datetime(available_at),
        digest,
        episode_id,
    )
    return source, {
        "fact_id": event_id.value,
        "episode_id": episode_id.value,
        "source_kind": kind,
        "source_context": context,
        "event_type": event_type,
        "source_ref": source_ref,
        "source_version": 1,
        "occurred_at": occurred_at,
        "available_at": available_at,
        "payload": payload,
        "payload_sha256": digest,
    }


def _episode_context(connection: Connection, fill_id: EntityId) -> dict[str, Any]:
    """Rebuild one closed lot from durable owner facts; report every missing prerequisite."""
    close = (
        connection.execute(
            text("""SELECT f.*,o.request_key,o.source_ref AS order_source,o.plan_id
        FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING (order_id)
        WHERE f.fill_id=:id"""),
            {"id": fill_id.value},
        )
        .mappings()
        .first()
    )
    if close is None:
        raise OperatorError("FILL_NOT_FOUND", "unknown simulation fill")
    result: dict[str, Any] = {"fill_id": str(fill_id), "ready": False, "missing": []}
    if close["order_source"] != "local-simulation:protection":
        result["missing"] = ["PROTECTIVE_EXIT_REQUIRED"]
        return result
    parts = close["request_key"].split(":")
    if len(parts) != 3 or parts[0] != "protection":
        result["missing"] = ["LOT_LINEAGE_MISSING"]
        return result
    try:
        lot_id = EntityId("position_lot", UUID(parts[1]))
    except ValueError:
        result["missing"] = ["LOT_LINEAGE_INVALID"]
        return result
    entries = (
        connection.execute(
            text("""SELECT f.*,o.request_key,o.plan_id,o.account_id,o.source_ref AS order_source,o.multiplier,
        o.stop_price,o.approved_loss_cap,o.risk_policy_ref,o.risk_policy_version,
        o.rule_version AS order_rule_version
        FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING (order_id)
        WHERE o.plan_id=:plan AND o.source_ref<>'local-simulation:protection'
        ORDER BY f.filled_at,f.fill_id"""),
            {"plan": close["plan_id"]},
        )
        .mappings()
        .all()
    )
    entry = next(
        (
            row
            for row in entries
            if EntityId.deterministic("position_lot", str(EntityId("fill", row["fill_id"]))) == lot_id
        ),
        None,
    )
    if entry is None:
        result["missing"] = ["ENTRY_FILL_MISSING"]
        return result
    exits = (
        connection.execute(
            text("""SELECT f.* FROM fao.grok_simulation_fill f
        JOIN fao.grok_simulation_order o USING (order_id)
        WHERE o.request_key LIKE :key AND o.source_ref='local-simulation:protection'
        ORDER BY f.filled_at,f.fill_id"""),
            {"key": f"protection:{lot_id.value}:%"},
        )
        .mappings()
        .all()
    )
    result["entry_fill_id"] = str(EntityId("fill", entry["fill_id"]))
    result["exit_fill_ids"] = [str(EntityId("fill", row["fill_id"])) for row in exits]
    result["instrument"] = entry["instrument"]
    result["closed_quantity"] = str(sum((row["quantity"] for row in exits), Decimal(0)))
    result["entry_quantity"] = str(entry["quantity"])
    if (
        sum((row["quantity"] for row in exits), Decimal(0)) != entry["quantity"]
        or connection.execute(
            text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_lot WHERE lot_id=:id)"),
            {"id": lot_id.value},
        ).scalar_one()
    ):
        result["missing"] = ["POSITION_STILL_OPEN"]
        return result
    decision = (
        connection.execute(
            text("""SELECT d.*,c.payload AS bot_payload,c.result AS command_result,c.submitted_at
        FROM fao.grok_simulation_decision d
        LEFT JOIN fao.grok_operator_command c ON c.request_id=d.request_key
        WHERE d.order_id=:id"""),
            {"id": entry["order_id"]},
        )
        .mappings()
        .first()
    )
    if decision is None or decision["bot_payload"] is None:
        result["missing"] = ["DECISION_SOURCE_MISSING"]
        return result
    bot_payload = decision["bot_payload"]
    if (decision["strategy_version"] is None and ("strategy_version" in bot_payload or "direction" in bot_payload)) or (
        decision["strategy_version"] is not None
        and (
            bot_payload.get("direction") != decision["proposal_direction"]
            or bot_payload.get("strategy_version") != decision["strategy_version"]
            or bot_payload.get("research_baseline_ref") != decision["research_baseline_ref"]
        )
    ):
        result["missing"] = ["STRATEGY_LINEAGE_MISMATCH"]
        return result
    if decision["proposal_direction"] is not None and decision["proposal_direction"] != entry["direction"]:
        result["missing"] = ["STRATEGY_DIRECTION_MISMATCH"]
        return result
    lineage = (
        {
            "proposal_direction": decision["proposal_direction"],
            "strategy_version": decision["strategy_version"],
            "research_baseline_ref": decision["research_baseline_ref"],
        }
        if decision["strategy_version"] is not None
        else None
    )
    command_result = decision["command_result"] or {}
    market_context = command_result.get("review_market_context")
    if (
        not isinstance(market_context, dict)
        or market_context.get("snapshot_id") != bot_payload.get("snapshot_id")
        or market_context.get("snapshot_sha256") != decision["snapshot_sha256"]
    ):
        result["missing"] = ["MARKET_CONTEXT_MISSING"]
        return result
    fill_uuids = [entry["fill_id"], *(row["fill_id"] for row in exits)]
    ledger = (
        connection.execute(
            text("""SELECT * FROM fao.grok_simulation_ledger
        WHERE fill_id=ANY(:fills) ORDER BY recorded_at,entry_id"""),
            {"fills": fill_uuids},
        )
        .mappings()
        .all()
    )
    # A fee row alone does not prove that the exit PnL was booked. Reconcile
    # every row against the fills before making accounting a source event.
    ledger_by_fill = {(row["fill_id"], row["entry_type"]): row for row in ledger}
    expected_ledger: dict[tuple[Any, str], Decimal] = {(row["fill_id"], "FEE"): -row["fee"] for row in (entry, *exits)}
    pnl_sign = Decimal(1) if entry["direction"] == "LONG" else Decimal(-1)
    for row in exits:
        exit_pnl = (row["price"] - entry["price"]) * row["quantity"] * pnl_sign * entry["multiplier"]
        if exit_pnl:
            expected_ledger[(row["fill_id"], "REALIZED_PNL")] = exit_pnl
    if set(ledger_by_fill) != set(expected_ledger) or any(
        ledger_by_fill[key]["amount"] != amount
        or ledger_by_fill[key]["account_id"] != entry["account_id"]
        or ledger_by_fill[key]["currency"] != "CNY"
        for key, amount in expected_ledger.items()
    ):
        result["missing"] = ["ACCOUNTING_SOURCE_MISSING"]
        return result
    episode_id = EntityId.deterministic("trade_episode", str(lot_id))
    facts: list[tuple[SourceEvent, dict[str, Any]]] = []
    facts.append(
        _source_fact(
            episode_id,
            "BOT",
            "GROK_OPERATOR",
            "DECISION",
            f"operator:{decision['request_key']}",
            decision["submitted_at"],
            decision["submitted_at"],
            {
                "proposal": {
                    key: _bounded_text(bot_payload[key])
                    for key in (
                        "action",
                        "direction",
                        "strategy_version",
                        "research_baseline_ref",
                        "thesis",
                        "invalidation",
                        "target_risk",
                        "exit_intent",
                        "stop_condition",
                        "max_loss",
                        "target_exposure",
                    )
                    if key in bot_payload
                },
                "proposal_sha256": canonical_sha256(_freeze_json(bot_payload)),
                **({"strategy_lineage": lineage} if lineage is not None else {}),
            },
        )
    )
    facts.append(
        _source_fact(
            episode_id,
            "SYSTEM",
            "SIMULATION",
            "DECISION",
            f"decision:{decision['request_key']}",
            decision["accepted_at"],
            decision["accepted_at"],
            {
                "decision": decision["decision"],
                "order_id": str(EntityId("order", entry["order_id"])),
                "snapshot_sha256": decision["snapshot_sha256"],
                **({"strategy_lineage": lineage} if lineage is not None else {}),
                "market_context": market_context,
                "owner_risk": {
                    "plan_id": str(EntityId("trade_plan", entry["plan_id"])),
                    "risk_policy_ref": entry["risk_policy_ref"],
                    "risk_policy_version": entry["risk_policy_version"],
                    "approved_quantity": str(entry["quantity"]),
                    "approved_loss_cap": str(entry["approved_loss_cap"]),
                    "stop_price": str(entry["stop_price"]),
                    "multiplier": str(entry["multiplier"]),
                    "rule_version": entry["order_rule_version"],
                },
            },
        )
    )
    for row in (entry, *exits):
        payload = {
            "fill_id": str(EntityId("fill", row["fill_id"])),
            "order_id": str(EntityId("order", row["order_id"])),
            "snapshot_id": str(EntityId("market_snapshot", row["snapshot_id"])),
            "instrument": row["instrument"],
            "direction": row["direction"],
            "quantity": str(row["quantity"]),
            "price": str(row["price"]),
            "fee": str(row["fee"]),
            "fill_model": row["fill_model"],
            "source_ref": row["source_ref"],
            **({"strategy_lineage": lineage} if lineage is not None else {}),
        }
        if row["fill_id"] != entry["fill_id"]:
            payload["trigger"] = "PROTECTIVE_STOP"
            payload["stop_price"] = str(entry["stop_price"])
        facts.append(
            _source_fact(
                episode_id,
                "SYSTEM",
                "SIMULATION",
                "EXECUTION",
                f"fill:{row['fill_id']}",
                row["filled_at"],
                row["filled_at"],
                payload,
            )
        )
    for row in ledger:
        payload = {
            "entry_id": str(EntityId("ledger_entry", row["entry_id"])),
            "fill_id": str(EntityId("fill", row["fill_id"])),
            "entry_type": row["entry_type"],
            "amount": str(row["amount"]),
            "currency": row["currency"],
        }
        facts.append(
            _source_fact(
                episode_id,
                "SYSTEM",
                "ACCOUNTING",
                "ACCOUNTING",
                f"ledger:{row['entry_id']}",
                row["recorded_at"],
                row["recorded_at"],
                payload,
            )
        )
    episode = TradeEpisode.rebuild(
        episode_id,
        EntityId.deterministic("decision_episode", decision["request_key"]),
        tuple(source for source, _ in facts),
    )
    pnl = sum((row["amount"] for row in ledger if row["entry_type"] == "REALIZED_PNL"), Decimal(0))
    fees = -sum((row["amount"] for row in ledger if row["entry_type"] == "FEE"), Decimal(0))
    result.update(
        {
            "ready": True,
            "episode_id": str(episode_id),
            "decision_request_id": decision["request_key"],
            "opened_at": _timestamp(entry["filled_at"]),
            "closed_at": _timestamp(exits[-1]["filled_at"]),
            "direction": entry["direction"],
            "multiplier": str(entry["multiplier"]),
            "stop_price": str(entry["stop_price"]),
            "realized_pnl": str(pnl),
            "fees": str(fees),
            "net_pnl": str(pnl - fees),
            **({"strategy_lineage": lineage} if lineage is not None else {}),
            "source_refs": [f"{source.event_type.lower()}:{source.event_id.value}" for source, _ in facts],
            "source_facts": [record for _, record in facts],
            "projection_sha256": episode.projection_hash,
        }
    )
    return result


def _public_episode(context: dict[str, Any]) -> dict[str, Any]:
    public = {key: value for key, value in context.items() if key != "source_facts"}
    public["source_refs"] = context.get("source_refs", [])[:128]
    facts = context.get("source_facts", ())
    public["review_facts"] = [
        {
            "source_kind": fact["source_kind"],
            "source_context": fact["source_context"],
            "event_type": fact["event_type"],
            "source_ref": fact["source_ref"],
            "occurred_at": _timestamp(fact["occurred_at"]),
            "payload_sha256": fact["payload_sha256"],
            "payload": fact["payload"],
        }
        for fact in facts[:128]
    ]
    public["review_facts_total"] = len(facts)
    public["review_facts_truncated"] = len(facts) > 128
    return public


def _bounded_text(value: object) -> str:
    return str(value)[:512]


def _review_market_context(snapshot: MarketSnapshot) -> dict[str, Any]:
    observation = snapshot.active_observations[-1]
    return {
        "snapshot_id": str(snapshot.snapshot_id),
        "snapshot_sha256": snapshot.expected_content_sha256,
        "as_of": _timestamp(snapshot.as_of.value),
        "instrument": snapshot.rule_resolution.rule.instrument.reference_id,
        "bid_price": None if observation.bid_price is None else str(observation.bid_price.amount),
        "ask_price": None if observation.ask_price is None else str(observation.ask_price.amount),
        "bid_size": None if observation.bid_size is None else str(observation.bid_size.amount),
        "ask_size": None if observation.ask_size is None else str(observation.ask_size.amount),
        "quality": snapshot.dataset_manifest.quality.level.value,
        "source_ref": str(snapshot_artifact_ref(snapshot).artifact_id),
    }


def _load_lesson_candidate(connection: Connection, candidate_id: EntityId) -> tuple[LessonCandidate, dict[str, Any]]:
    row = (
        connection.execute(
            text("""SELECT c.candidate,c.content_sha256,c.instrument,c.episode_id,r.reflection
                FROM fao.grok_learning_lesson_candidate c
                JOIN fao.grok_learning_trade_review r USING (review_id)
                WHERE c.candidate_id=:id"""),
            {"id": candidate_id.value},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise OperatorError("CANDIDATE_NOT_FOUND", "unknown lesson candidate")
    data = row["candidate"]
    reflection_data = row["reflection"]
    try:
        reflection = Reflection(
            str(EntityId("trade_episode", row["episode_id"])),
            reflection_data["observation"],
            reflection_data["lesson_candidate"],
            tuple(reflection_data["evidence_refs"]),
        )
        candidate = LessonCandidate(
            str(candidate_id),
            reflection,
            tuple(data["evidence_requirements"]),
            tuple(data["scope"]),
            Decimal(data["confidence"]),
            data["expiry_policy"],
            data["validation_plan"],
        )
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise OperatorError("CANDIDATE_INVALID", "stored candidate is not a valid typed lesson") from exc
    if candidate.content_sha256 != row["content_sha256"]:
        raise OperatorError("CANDIDATE_CONFLICT", "stored lesson candidate digest differs from source review")
    return candidate, dict(row)


def _persist_episode(connection: Connection, context: dict[str, Any], now: datetime) -> None:
    episode = _entity(context["episode_id"], "trade_episode", "INVALID_EPISODE_ID")
    decision = EntityId.deterministic("decision_episode", context["decision_request_id"])
    entry = _entity(context["entry_fill_id"], "fill", "INVALID_FILL_ID")
    connection.execute(
        text("""INSERT INTO fao.grok_learning_episode
        (episode_id,decision_episode_id,entry_fill_id,exit_fill_ids,instrument,direction,quantity,
         opened_at,closed_at,system_facts,projection_sha256,created_at)
        VALUES (:episode,:decision,:entry,CAST(:exits AS jsonb),:instrument,:direction,:quantity,
         :opened,:closed,CAST(:facts AS jsonb),:sha,:now) ON CONFLICT (episode_id) DO NOTHING"""),
        {
            "episode": episode.value,
            "decision": decision.value,
            "entry": entry.value,
            "exits": json.dumps(context["exit_fill_ids"]),
            "instrument": context["instrument"],
            "direction": context["direction"],
            "quantity": context["entry_quantity"],
            "opened": datetime.fromisoformat(context["opened_at"]),
            "closed": datetime.fromisoformat(context["closed_at"]),
            "facts": _json(
                {key: value for key, value in _public_episode(context).items() if key not in {"missing", "ready"}}
            ),
            "sha": context["projection_sha256"],
            "now": now,
        },
    )
    stored = connection.execute(
        text("SELECT projection_sha256 FROM fao.grok_learning_episode WHERE episode_id=:id"),
        {"id": episode.value},
    ).scalar_one()
    if stored != context["projection_sha256"]:
        raise OperatorError("EPISODE_CONFLICT", "persisted episode has different source facts")
    for fact in context["source_facts"]:
        connection.execute(
            text("""INSERT INTO fao.grok_learning_source_fact
            (fact_id,episode_id,source_kind,source_context,event_type,source_ref,source_version,
             occurred_at,available_at,payload,payload_sha256)
            VALUES (:fact_id,:episode_id,:source_kind,:source_context,:event_type,:source_ref,
             :source_version,:occurred_at,:available_at,CAST(:payload AS jsonb),:payload_sha256)
            ON CONFLICT (fact_id) DO NOTHING"""),
            {**fact, "payload": _json(fact["payload"])},
        )


def _market_health(connection: Connection, actual_contract: str, now: datetime) -> tuple[bool, str | None]:
    """Only global and contract-relevant feed outages block a new proposal."""
    service = (
        connection.execute(text("SELECT status,heartbeat_at FROM fao.grok_simulation_service WHERE singleton"))
        .mappings()
        .first()
    )
    if service is not None and (service["status"] == "STOPPED" or now - service["heartbeat_at"] > timedelta(minutes=2)):
        return False, "SERVICE_UNAVAILABLE"
    exchange, variety, _ = _identity(actual_contract)
    outages = (
        connection.execute(text("SELECT symbol FROM fao.grok_simulation_outage WHERE ended_at IS NULL")).scalars().all()
    )
    for symbol in outages:
        if symbol is None:
            return False, "GLOBAL_FEED_OUTAGE"
        outage_exchange, outage_variety, is_main = _identity(symbol)
        if (
            outage_exchange == exchange
            and outage_variety == variety
            and (is_main or symbol.upper() == actual_contract.upper())
        ):
            return False, "CONTRACT_FEED_OUTAGE"
    return True, None


def _validate_source_replacement_payload(body: Mapping[str, Any]) -> None:
    required = {
        "expected_generation",
        "expected_config_version",
        "old_outage_id",
        "old_symbol",
        "expected_old_started_at",
        "new_symbol",
        "evidence_ref",
    }
    if set(body) != required:
        raise OperatorError(
            "INVALID_INPUT",
            "source replacement requires exact config/generation, outage identity, old/new symbols and evidence",
        )
    if any(type(body[key]) is not int or body[key] < 1 for key in ("expected_generation", "old_outage_id")):
        raise OperatorError("INVALID_INPUT", "source replacement generation and outage id must be positive integers")
    if not isinstance(body["expected_config_version"], str) or not _SHA256.fullmatch(body["expected_config_version"]):
        raise OperatorError("INVALID_INPUT", "source replacement requires an exact config SHA256")
    if any(
        not isinstance(body[key], str) or not 1 <= len(body[key]) <= 512
        for key in ("old_symbol", "new_symbol", "evidence_ref")
    ):
        raise OperatorError("INVALID_INPUT", "source replacement symbols/evidence must be nonempty bounded text")
    try:
        stamp = datetime.fromisoformat(body["expected_old_started_at"])
        if stamp.tzinfo is None:
            raise ValueError("aware timestamp required")
        _identity(body["old_symbol"])
        _identity(body["new_symbol"])
    except ValueError, TypeError, TqQuoteError:
        raise OperatorError(
            "INVALID_INPUT", "source replacement requires valid symbols and an aware outage timestamp"
        ) from None


class OperatorPort:
    """Restricted CLI side: enqueue intent and read projections only."""

    def submit(
        self, connection: Connection, command: str, request_id: str, payload: object, now: datetime | None = None
    ) -> dict[str, Any]:
        if command not in _MUTATIONS:
            raise OperatorError("UNKNOWN_COMMAND", "unsupported operator mutation")
        if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
            raise OperatorError("INVALID_REQUEST_ID", "request id must be 1-128 stable ASCII characters")
        body = _validate_json(payload)
        if command == "market.resolve-source-replacement":
            _validate_source_replacement_payload(body)
        if command in {"account.init", "pause", "resume"} and body:
            raise OperatorError("INVALID_INPUT", "command accepts an empty JSON object only")
        if command == "tasks.claim" and (set(body) - {"kind"} or body.get("kind") not in _WORK_KINDS):
            raise OperatorError("INVALID_INPUT", "claim accepts an optional supported kind")
        if command == "routine.checkin" and (
            set(body) != {"state_digest", "notified"}
            or not isinstance(body["state_digest"], str)
            or not _SHA256.fullmatch(body["state_digest"])
            or not isinstance(body["notified"], bool)
        ):
            raise OperatorError("INVALID_INPUT", "routine check-in requires state_digest and boolean notified")
        if command in {"tasks.complete", "tasks.fail"} and set(body) != {"work_id", "claim_request_id", "outcome"}:
            raise OperatorError("INVALID_INPUT", "work outcome requires work_id, claim_request_id, and outcome")
        digest = canonical_sha256({"command": command, "payload": _freeze_json(body)})
        timestamp = now or datetime.now(UTC)
        task_id = EntityId.deterministic("operator_task", request_id)
        producer_claim = None
        if command == "proposal.submit":
            from futures_agent_os.decision.producer_fence import available, claim_for_strategy

            if available(connection):
                account = connection.execute(
                    text("SELECT account_id FROM fao.grok_simulation_account WHERE singleton")
                ).scalar_one_or_none()
                producer_claim = (
                    claim_for_strategy(connection, account, body.get("strategy_version", GROK_SIM_STRATEGY_VERSION))
                    if account
                    else None
                )
        connection.execute(
            text("""INSERT INTO fao.grok_operator_command
            (request_id,command,payload,content_sha256,status,submitted_at,producer_claim)
            VALUES (:request,:command,CAST(:payload AS jsonb),:digest,'PENDING',:now,CAST(:producer_claim AS jsonb))
            ON CONFLICT (request_id) DO NOTHING"""),
            {
                "request": request_id,
                "command": command,
                "payload": _json(body),
                "digest": digest,
                "now": timestamp,
                "producer_claim": _json(producer_claim) if producer_claim is not None else None,
            },
        )
        row = (
            connection.execute(
                text("""SELECT command,content_sha256,status,error_code,result,submitted_at
            FROM fao.grok_operator_command WHERE request_id=:request"""),
                {"request": request_id},
            )
            .mappings()
            .one()
        )
        if row["content_sha256"] != digest or row["command"] != command:
            raise OperatorError("IDEMPOTENCY_CONFLICT", "request id was already used for different content")
        connection.execute(
            text("""INSERT INTO fao.grok_operator_task
            (task_id,request_id,status,created_at,updated_at)
            VALUES (:task,:request,:status,:created,:created)
            ON CONFLICT (request_id) DO NOTHING"""),
            {"task": task_id.value, "request": request_id, "status": row["status"], "created": row["submitted_at"]},
        )
        return _response(
            request_id,
            row["status"],
            {"task_id": str(task_id), "submitted_at": _timestamp(row["submitted_at"]), **(row["result"] or {})},
            row["error_code"],
        )

    def task(self, connection: Connection, task_id: str) -> dict[str, Any]:
        try:
            identifier = EntityId.parse(task_id)
            if identifier.namespace != "operator_task":
                raise ValueError("wrong task namespace")
        except (ValueError, TypeError) as exc:
            raise OperatorError("INVALID_TASK_ID", "task id must be a canonical operator_task id") from exc
        row = (
            connection.execute(
                text("""SELECT t.request_id,t.status,t.created_at,t.updated_at,
            c.command,c.error_code,c.result FROM fao.grok_operator_task t
            JOIN fao.grok_operator_command c USING (request_id) WHERE t.task_id=:task"""),
                {"task": identifier.value},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise OperatorError("TASK_NOT_FOUND", "unknown operator task")
        return _response(
            row["request_id"],
            row["status"],
            {
                "task_id": task_id,
                "command": row["command"],
                "created_at": _timestamp(row["created_at"]),
                "updated_at": _timestamp(row["updated_at"]),
                **(row["result"] or {}),
            },
            row["error_code"],
        )

    def status(self, connection: Connection, *, now: datetime | None = None) -> dict[str, Any]:
        service = (
            connection.execute(
                text("""SELECT status,heartbeat_at,last_quote_at,last_snapshot_id
            FROM fao.grok_simulation_service WHERE singleton""")
            )
            .mappings()
            .first()
        )
        control = connection.execute(text("SELECT paused,updated_at FROM fao.grok_operator_control WHERE singleton"))
        control_row = control.mappings().first()
        pending = connection.execute(text("SELECT count(*) FROM fao.grok_operator_task WHERE status='PENDING'"))
        account = connection.execute(text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_account WHERE singleton)"))
        current = now or datetime.now(UTC)
        work_counts = connection.execute(
            text("""SELECT count(*) FILTER (WHERE kind='RESEARCH_CONTEXT'),
                count(*) FILTER (WHERE kind='TRADE_REVIEW'),
                count(*) FILTER (WHERE kind='DAILY_REPORT'),
                count(*) FILTER (WHERE kind='STRATEGY_COMPARISON') FROM fao.grok_operator_work
                WHERE status='PENDING' AND due_at<=:now AND (expires_at IS NULL OR expires_at>:now)
                AND (kind!='RESEARCH_CONTEXT' OR (payload->>'expires_at')::timestamptz>:now)"""),
            {"now": current},
        ).one()
        return _response(
            None,
            "OK",
            {
                "service": None
                if service is None
                else {
                    "status": service["status"],
                    "heartbeat_stale": current - service["heartbeat_at"] > timedelta(minutes=2),
                    "heartbeat_at": _timestamp(service["heartbeat_at"]),
                    "last_quote_at": None if service["last_quote_at"] is None else _timestamp(service["last_quote_at"]),
                    "last_snapshot_id": None
                    if service["last_snapshot_id"] is None
                    else str(service["last_snapshot_id"]),
                },
                "account_initialized": bool(account.scalar_one()),
                "paused": bool(control_row["paused"]) if control_row else False,
                "pending_tasks": pending.scalar_one(),
                "pending_research_work": work_counts[0],
                "pending_review_work": work_counts[1],
                "pending_daily_report_work": work_counts[2],
                "pending_strategy_comparison_work": work_counts[3],
                "execution_authority": False,
            },
        )

    def account(self, connection: Connection) -> dict[str, Any]:
        row = (
            connection.execute(
                text("""SELECT account_id,initial_cash,cash,realized_pnl,fees
            FROM fao.grok_simulation_account WHERE singleton""")
            )
            .mappings()
            .first()
        )
        if row is None:
            raise OperatorError("ACCOUNT_NOT_INITIALIZED", "simulation account has not been initialized")
        positions = (
            connection.execute(
                text("""SELECT lot_id,instrument,direction,quantity,average_price,
            multiplier,margin,stop_price,opened_at FROM fao.grok_simulation_lot
            WHERE account_id=:account ORDER BY opened_at,lot_id"""),
                {"account": row["account_id"]},
            )
            .mappings()
            .all()
        )
        pending = connection.execute(
            text("""SELECT count(*) FROM fao.grok_simulation_order
            WHERE account_id=:account AND status IN ('WORKING','PARTIALLY_FILLED')"""),
            {"account": row["account_id"]},
        ).scalar_one()
        return _response(
            None,
            "OK",
            {
                "account_id": str(EntityId("simulation_account", row["account_id"])),
                "initial_cash": str(row["initial_cash"]),
                "cash": str(row["cash"]),
                "realized_pnl": str(row["realized_pnl"]),
                "fees": str(row["fees"]),
                "pending_orders": pending,
                "positions": [
                    {
                        "lot_id": str(EntityId("position_lot", lot["lot_id"])),
                        "instrument": lot["instrument"],
                        "direction": lot["direction"],
                        "quantity": str(lot["quantity"]),
                        "average_price": str(lot["average_price"]),
                        "multiplier": str(lot["multiplier"]),
                        "margin": str(lot["margin"]),
                        "stop_price": str(lot["stop_price"]),
                        "opened_at": _timestamp(lot["opened_at"]),
                        "protected": lot["stop_price"] > 0,
                    }
                    for lot in positions
                ],
            },
        )

    def context(
        self, connection: Connection, *, instrument: str | None = None, now: datetime | None = None
    ) -> dict[str, Any]:
        if instrument is None:
            row = connection.execute(text("SELECT payload FROM fao.grok_operator_context WHERE singleton"))
        else:
            try:
                _, _, is_main = _identity(instrument)
            except TqQuoteError as exc:
                raise OperatorError(
                    "INVALID_INSTRUMENT", "instrument must be an exact listed futures contract"
                ) from exc
            if is_main:
                raise OperatorError("INVALID_INSTRUMENT", "instrument must be an exact listed futures contract")
            row = connection.execute(
                text("SELECT payload FROM fao.grok_operator_context_by_instrument WHERE instrument=:instrument"),
                {"instrument": instrument.upper()},
            )
        context = row.scalar_one_or_none()
        if context is None:
            raise OperatorError("SNAPSHOT_UNAVAILABLE", "service has not published a qualified market snapshot")
        result = dict(context)
        current = now or datetime.now(UTC)
        as_of = datetime.fromisoformat(result["as_of"])
        result["stale"] = datetime.fromisoformat(result["expires_at"]) <= current
        healthy, reason = _market_health(connection, result["instrument"], current)
        result["proposal_eligible"] = as_of <= current and not result["stale"] and healthy
        result["supported_strategy_versions"] = [GROK_SIM_STRATEGY_VERSION]
        result["ineligibility_reason"] = (
            "SNAPSHOT_NOT_YET_AVAILABLE" if as_of > current else "SNAPSHOT_STALE" if result["stale"] else reason
        )
        return _response(None, "OK", result)

    def market_history(
        self,
        connection: Connection,
        *,
        instrument: str,
        as_of: str | None = None,
        trading_date: str | None = None,
        lookback_minutes: int = 120,
        max_records: int = 100,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        try:
            result = quote_history(
                connection,
                instrument=instrument,
                as_of=as_of,
                trading_date=trading_date,
                lookback_minutes=lookback_minutes,
                max_records=max_records,
                now=now,
            )
        except QuoteHistoryError as exc:
            raise OperatorError(exc.code, str(exc)) from exc
        return _response(None, "OK", result)

    def daily_report(
        self,
        connection: Connection,
        *,
        trading_date: str | None = None,
        preview: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current = now or datetime.now(UTC)
        if preview:
            if trading_date is not None:
                raise OperatorError("INVALID_INPUT", "preview covers the open window after the latest report")
            try:
                return _response(None, "OK", preview_report(connection, current))
            except ValueError as exc:
                raise OperatorError("ACCOUNT_NOT_INITIALIZED", str(exc)) from exc
        day = None
        if trading_date is not None:
            try:
                day = date.fromisoformat(trading_date)
            except ValueError as exc:
                raise OperatorError("INVALID_TRADING_DATE", "trading date must be YYYY-MM-DD") from exc
        report = stored_report(connection, day)
        if report is None:
            raise OperatorError("REPORT_NOT_GENERATED", "no frozen daily report exists for that trading date")
        return _response(None, "OK", report)

    def weekly_report(self, connection: Connection, *, week_ending: str | None = None) -> dict[str, Any]:
        week = None
        if week_ending is not None:
            try:
                week = date.fromisoformat(week_ending)
            except ValueError as exc:
                raise OperatorError("INVALID_TRADING_DATE", "week ending must be YYYY-MM-DD") from exc
            if week.weekday() != 5:
                raise OperatorError("INVALID_WEEK_ENDING", "week ending must be a Saturday")
        report = stored_weekly_report(connection, week)
        if report is None:
            raise OperatorError("REPORT_NOT_GENERATED", "no frozen weekly comparison exists for that Saturday")
        return _response(None, "OK", report)

    def routine(self, connection: Connection, *, now: datetime | None = None) -> dict[str, Any]:
        current = now or datetime.now(UTC)
        try:
            eligible = bool(self.context(connection, now=current)["result"]["proposal_eligible"])
        except OperatorError:
            eligible = False
        return _response(None, "OK", routine_projection(connection, current, context_eligible=eligible))

    def service_guard(self, connection: Connection, action: str, *, now: datetime | None = None) -> dict[str, Any]:
        if action not in ("status", "start", "stop", "restart"):
            raise OperatorError("INVALID_INPUT", "unsupported service action")
        return service_guard(connection, action, now or datetime.now(UTC))

    def reviews(self, connection: Connection, fill_id: str | None = None) -> dict[str, Any]:
        if fill_id is not None:
            try:
                identifier = EntityId.parse(fill_id)
                if identifier.namespace != "fill":
                    raise ValueError("wrong fill namespace")
            except (ValueError, TypeError) as exc:
                raise OperatorError("INVALID_FILL_ID", "fill id must be canonical") from exc
            clause = "AND f.fill_id=:fill"
            params: dict[str, Any] = {"fill": identifier.value}
        else:
            clause = "AND f.source_ref='local-simulation:protection' AND r.review_id IS NULL"
            params = {}
        rows = (
            connection.execute(
                text(f"""SELECT f.fill_id,f.order_id,f.snapshot_id,f.instrument,
            f.direction,f.quantity,f.price,f.fee,f.filled_at,f.source_ref,
            r.judgment,r.submitted_at FROM fao.grok_simulation_fill f
            LEFT JOIN fao.grok_operator_review r ON r.fill_id=f.fill_id
            WHERE TRUE {clause} ORDER BY f.filled_at,f.fill_id LIMIT 100"""),
                params,
            )
            .mappings()
            .all()
        )
        if fill_id is not None and not rows:
            raise OperatorError("FILL_NOT_FOUND", "unknown simulation fill")
        return _response(
            None,
            "OK",
            {
                "reviews": [
                    {
                        "fill_id": str(EntityId("fill", row["fill_id"])),
                        "order_id": str(EntityId("order", row["order_id"])),
                        "snapshot_id": str(EntityId("market_snapshot", row["snapshot_id"])),
                        "instrument": row["instrument"],
                        "direction": row["direction"],
                        "quantity": str(row["quantity"]),
                        "price": str(row["price"]),
                        "fee": str(row["fee"]),
                        "filled_at": _timestamp(row["filled_at"]),
                        "source_ref": row["source_ref"],
                        "judgment": row["judgment"],
                        "reviewed_at": None if row["submitted_at"] is None else _timestamp(row["submitted_at"]),
                        "episode": self._review_episode(connection, EntityId("fill", row["fill_id"])),
                    }
                    for row in rows
                ]
            },
        )

    @staticmethod
    def _review_episode(connection: Connection, fill_id: EntityId) -> dict[str, Any]:
        context = _public_episode(_episode_context(connection, fill_id))
        if not context["ready"]:
            return context
        episode = _entity(context["episode_id"], "trade_episode", "INVALID_EPISODE_ID")
        review = (
            connection.execute(
                text("""SELECT review_id,trade_review,reflection,submitted_at
            FROM fao.grok_learning_trade_review WHERE episode_id=:id"""),
                {"id": episode.value},
            )
            .mappings()
            .first()
        )
        context["trade_review"] = (
            None
            if review is None
            else {
                "review_id": str(EntityId("trade_review", review["review_id"])),
                "judgment": review["trade_review"],
                "reflection": review["reflection"],
                "submitted_at": _timestamp(review["submitted_at"]),
            }
        )
        feedback = (
            connection.execute(
                text("""SELECT feedback_id,source_ref,feedback,submitted_at FROM fao.grok_learning_feedback
            WHERE episode_id=:id ORDER BY submitted_at,feedback_id"""),
                {"id": episode.value},
            )
            .mappings()
            .all()
        )
        context["user_feedback"] = [
            {
                "feedback_id": str(EntityId("user_feedback", item["feedback_id"])),
                "source_ref": item["source_ref"],
                "feedback": item["feedback"],
                "submitted_at": _timestamp(item["submitted_at"]),
            }
            for item in feedback
        ]
        return context

    def lessons(self, connection: Connection, *, instrument: str | None = None) -> dict[str, Any]:
        if instrument is not None and (not instrument.strip() or len(instrument) > 128):
            raise OperatorError("INVALID_INPUT", "instrument filter must be nonempty and at most 128 characters")
        rows = (
            connection.execute(
                text("""SELECT candidate_id,episode_id,instrument,candidate,content_sha256,status,
            activation_allowed,created_at FROM fao.grok_learning_lesson_candidate
            WHERE CAST(:instrument AS text) IS NULL OR instrument=:instrument
            ORDER BY created_at DESC,candidate_id LIMIT 100"""),
                {"instrument": instrument},
            )
            .mappings()
            .all()
        )
        lessons = []
        for row in rows:
            experiments = (
                connection.execute(
                    text("""SELECT content_sha256,research_episode_id,dataset_manifest_sha256,
                source_code_ref,verdict,recorded_at FROM fao.grok_learning_experiment
                WHERE candidate_id=:id ORDER BY recorded_at,content_sha256"""),
                    {"id": row["candidate_id"]},
                )
                .mappings()
                .all()
            )
            validations = (
                connection.execute(
                    text("""SELECT validation_id,experiment_sha256,verdict,reason_codes,source_refs,recorded_at
                        FROM fao.grok_learning_validation WHERE candidate_id=:id
                        ORDER BY recorded_at,validation_id"""),
                    {"id": row["candidate_id"]},
                )
                .mappings()
                .all()
            )
            suggestions = (
                connection.execute(
                    text("""SELECT suggestion_id,validation_id,recommendation,baseline_strategy_ref,
                        config_changes,rationale,source_refs,status,activation_allowed,created_at
                        FROM fao.grok_learning_upgrade_suggestion WHERE candidate_id=:id
                        ORDER BY created_at,suggestion_id"""),
                    {"id": row["candidate_id"]},
                )
                .mappings()
                .all()
            )
            lessons.append(
                {
                    "candidate_id": str(EntityId("lesson_candidate", row["candidate_id"])),
                    "episode_id": str(EntityId("trade_episode", row["episode_id"])),
                    "instrument": row["instrument"],
                    "candidate": row["candidate"],
                    "content_sha256": row["content_sha256"],
                    "status": row["status"],
                    "activation_allowed": row["activation_allowed"],
                    "created_at": _timestamp(row["created_at"]),
                    "experiments": [
                        {
                            "content_sha256": item["content_sha256"],
                            "research_episode_id": item["research_episode_id"],
                            "dataset_manifest_sha256": item["dataset_manifest_sha256"],
                            "source_code_ref": item["source_code_ref"],
                            "verdict": item["verdict"],
                            "recorded_at": _timestamp(item["recorded_at"]),
                        }
                        for item in experiments
                    ],
                    "validations": [
                        {
                            "validation_id": str(EntityId("lesson_validation", item["validation_id"])),
                            "experiment_sha256": item["experiment_sha256"],
                            "verdict": item["verdict"],
                            "reason_codes": item["reason_codes"],
                            "source_refs": item["source_refs"],
                            "recorded_at": _timestamp(item["recorded_at"]),
                        }
                        for item in validations
                    ],
                    "upgrade_suggestions": [
                        {
                            "suggestion_id": str(EntityId("strategy_upgrade_suggestion", item["suggestion_id"])),
                            "validation_id": str(EntityId("lesson_validation", item["validation_id"])),
                            "recommendation": item["recommendation"],
                            "baseline_strategy_ref": item["baseline_strategy_ref"],
                            "config_changes": item["config_changes"],
                            "rationale": item["rationale"],
                            "source_refs": item["source_refs"],
                            "status": item["status"],
                            "activation_allowed": item["activation_allowed"],
                            "created_at": _timestamp(item["created_at"]),
                        }
                        for item in suggestions
                    ],
                }
            )
        return _response(None, "OK", {"lessons": lessons})


class OperatorProcessor:
    """Single service worker. Each command and its task/outbox commit atomically."""

    def __init__(
        self,
        *,
        snapshot_provider: Callable[[], MarketSnapshot | None] | None = None,
        snapshot_resolver: Callable[[str], MarketSnapshot | None] | None = None,
        constitution: RiskConstitution | None = None,
        source_replacement_context_provider: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> None:
        self.source_replacement_context_provider = source_replacement_context_provider
        self.snapshot_provider = snapshot_provider or (lambda: None)
        self.snapshot_resolver = snapshot_resolver
        self.constitution = constitution
        self.simulation = PersistentSimulation()
        self._next_schedule_check: datetime | None = None

    def _resolve_source_replacement(self, connection: Connection, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Resolve one retired feed outage through current consumed source truth.

        This is an operator-audited replacement, not recovery of the old vendor
        feed. Control/account locks serialize with the normal quote owner; the
        outage->service suffix matches that owner's recovery update order.
        """
        from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff
        from futures_agent_os.adapters.tqsdk_use_admission import TqSourceUseGrant, TqUse
        from futures_agent_os.reference_market_data import TradingDateService, ContractRuleResolver, SessionPhase
        from futures_agent_os.shared_kernel import Failure, ShanghaiTimestamp
        from zoneinfo import ZoneInfo

        _validate_source_replacement_payload(payload)
        if self.source_replacement_context_provider is None:
            raise OperatorError("SOURCE_REPLACEMENT_UNAVAILABLE", "runtime source provenance is unavailable")
        context = self.source_replacement_context_provider(payload["new_symbol"])
        config = context.get("installed_runtime")
        if not isinstance(config, Mapping) or config.get("real_routing_enabled") is not False:
            raise OperatorError("SOURCE_REPLACEMENT_UNAVAILABLE", "installed simulation authority is unavailable")
        control = (
            connection.execute(
                text("SELECT paused,stop_token FROM fao.grok_operator_control WHERE singleton FOR UPDATE")
            )
            .mappings()
            .one_or_none()
        )
        if control is None or control["paused"] is not True or control["stop_token"] is not None:
            raise OperatorError(
                "SOURCE_REPLACEMENT_NOT_PAUSED", "replacement requires paused control and verified cleared stop fence"
            )
        account = (
            connection.execute(text("SELECT account_id FROM fao.grok_simulation_account WHERE singleton FOR UPDATE"))
            .mappings()
            .one_or_none()
        )
        if account is None or EntityId.parse(config["account_id"]).value != account["account_id"]:
            raise OperatorError("SOURCE_REPLACEMENT_ACCOUNT", "installed account differs from current owner")
        producer = (
            connection.execute(
                text(
                    "SELECT * FROM fao.arch_producer_binding WHERE account_id=:account AND decision_scope=:scope FOR UPDATE"
                ),
                {"account": account["account_id"], "scope": config["decision_scope"]},
            )
            .mappings()
            .one_or_none()
        )
        outage = (
            connection.execute(
                text("SELECT * FROM fao.grok_simulation_outage WHERE outage_id=:id FOR UPDATE"),
                {"id": payload["old_outage_id"]},
            )
            .mappings()
            .one_or_none()
        )
        service = (
            connection.execute(text("SELECT * FROM fao.grok_simulation_service WHERE singleton FOR UPDATE"))
            .mappings()
            .one_or_none()
        )
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        if (
            producer is None
            or producer["producer_id"] != "internal-main"
            or producer["generation"] != payload["expected_generation"]
            or producer["config_version"] != payload["expected_config_version"]
            or config["config_version"] != payload["expected_config_version"]
        ):
            raise OperatorError("SOURCE_REPLACEMENT_CONFIG", "current producer generation/config differs")
        if connection.execute(
            text(
                "SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_lot WHERE account_id=:account) OR EXISTS(SELECT 1 FROM fao.grok_simulation_order WHERE account_id=:account AND status IN ('WORKING','PARTIALLY_FILLED'))"
            ),
            {"account": account["account_id"]},
        ).scalar_one():
            raise OperatorError(
                "SOURCE_REPLACEMENT_EXPOSURE", "replacement requires flat account and no working orders"
            )
        if (
            outage is None
            or outage["ended_at"] is not None
            or outage["started_at"] > now
            or outage["symbol"] != payload["old_symbol"]
            or outage["started_at"] != datetime.fromisoformat(payload["expected_old_started_at"])
        ):
            raise OperatorError("SOURCE_REPLACEMENT_OUTAGE", "exact expected outage is no longer open")
        old_exchange, old_variety, old_main = _identity(payload["old_symbol"])
        new_exchange, new_variety, new_main = _identity(payload["new_symbol"])
        configured = context.get("configured_symbols", ())
        if (
            not old_main
            or new_main
            or (old_exchange, old_variety) != (new_exchange, new_variety)
            or payload["old_symbol"] in configured
            or payload["new_symbol"] not in configured
            or payload["new_symbol"].upper() != config["instrument"].upper()
        ):
            raise OperatorError(
                "SOURCE_REPLACEMENT_SYMBOL",
                "replacement must retire the old main alias for the configured authorized exact contract",
            )
        snapshot = context.get("snapshot")
        if (
            not isinstance(snapshot, MarketSnapshot)
            or service is None
            or service["status"] not in {"RUNNING", "RECOVERING"}
            or context.get("started_at") is None
            or context["started_at"] != service["started_at"]
        ):
            raise OperatorError(
                "SOURCE_REPLACEMENT_INSTANCE", "current service instance has no consumed replacement snapshot"
            )
        event = (
            connection.execute(
                text("SELECT * FROM fao.grok_simulation_market_event WHERE snapshot_id=:id"),
                {"id": snapshot.snapshot_id.value},
            )
            .mappings()
            .one_or_none()
        )
        times = (
            []
            if event is None
            else [snapshot.as_of.value, event["event_time"], event["available_time"], event["processed_at"]]
        )
        if (
            event is None
            or event["status"] != "CONSUMED"
            or event["snapshot_sha256"] != snapshot.expected_content_sha256
            or event["source_ref"] != snapshot.active_observations[-1].source.source_ref
            or event["instrument"] != config["instrument"]
            or snapshot.rule_resolution.rule.instrument.reference_id != config["instrument"]
            or any(
                stamp < service["started_at"] or stamp > now or (now - stamp).total_seconds() > 30 for stamp in times
            )
            or snapshot.dataset_manifest.quality.level is not DataQualityLevel.Q4_EXECUTION
            or snapshot.eligible_for(SnapshotPurpose.EXECUTION) is not None
        ):
            raise OperatorError(
                "SOURCE_REPLACEMENT_SNAPSHOT",
                "replacement requires exact fresh post-start consumed Q4 with matching immutable identity",
            )
        as_of = RecordedAt.from_datetime(now)
        calendar = TradingDateService(snapshot.trading_calendar).resolve(
            snapshot.rule_resolution.rule.instrument.variety,
            ShanghaiTimestamp.from_iso(now.astimezone(ZoneInfo("Asia/Shanghai")).isoformat()),
            as_of,
        )
        if (
            isinstance(calendar, Failure)
            or calendar.phase is not SessionPhase.CONTINUOUS
            or calendar.trading_date != snapshot.trading_date_resolution.trading_date
        ):
            raise OperatorError(
                "SOURCE_REPLACEMENT_CALENDAR", "current continuous calendar does not support this snapshot"
            )
        rule = ContractRuleResolver(snapshot.contract_rule_registry).resolve(
            snapshot.rule_resolution.rule.instrument, calendar.trading_date, as_of
        )
        if isinstance(rule, Failure) or rule.rule != snapshot.rule_resolution.rule:
            raise OperatorError("SOURCE_REPLACEMENT_RULE", "current exact contract rule differs")
        required = {TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION, TqUse.LOCAL_RAW_RETENTION}
        grants = [
            g
            for g in context.get("grants", ())
            if isinstance(g, TqSourceUseGrant)
            and g.source_ref == event["source_ref"]
            and f"{new_exchange.value}.{new_variety}" in g.varieties
            and required <= g.allowed_uses
            and g.recorded_at.value <= now < g.effective_until.value
        ]
        if len(grants) != 1:
            raise OperatorError(
                "SOURCE_REPLACEMENT_GRANT", "current exact source-use grant is unavailable or ambiguous"
            )
        try:
            authority = authority_cutoff(
                connection, config, now + timedelta(microseconds=1), now, config["qualified_run_versions"][0]
            )
        except ValueError, KeyError, TypeError, IndexError:
            raise OperatorError(
                "SOURCE_REPLACEMENT_AUTHORITY",
                "current canonical Mode/Mandate does not support the installed exact scope",
            ) from None
        changed = connection.execute(
            text(
                "UPDATE fao.grok_simulation_outage SET ended_at=:now,recovered_snapshot_id=:snapshot WHERE outage_id=:id AND ended_at IS NULL"
            ),
            {"now": now, "snapshot": snapshot.snapshot_id.value, "id": outage["outage_id"]},
        )
        if changed.rowcount != 1:
            raise OperatorError("SOURCE_REPLACEMENT_OUTAGE", "outage changed concurrently")
        return {
            "resolution_kind": "SOURCE_REPLACEMENT",
            "vendor_old_source_recovered": False,
            "outage_id": outage["outage_id"],
            "old_symbol": outage["symbol"],
            "old_reason": outage["reason"],
            "old_started_at": outage["started_at"].isoformat(),
            "new_symbol": payload["new_symbol"],
            "replacement_snapshot_id": str(snapshot.snapshot_id),
            "replacement_snapshot_sha256": snapshot.expected_content_sha256,
            "service_started_at": service["started_at"].isoformat(),
            "producer_generation": producer["generation"],
            "config_version": config["config_version"],
            "authority": authority,
            "source_grant_sha256": grants[0].content_sha256,
            "evidence_ref": payload["evidence_ref"],
            "resolved_at": now.isoformat(),
            "service_health_write": False,
            "resume_performed": False,
        }

    def publish_scheduled_work(self, connection: Connection, now: datetime) -> int:
        """Throttled service hook; missed report cutoffs are backfilled in date order."""
        if self._next_schedule_check is not None and now < self._next_schedule_check:
            return 0
        self._next_schedule_check = now + timedelta(seconds=30)
        return publish_daily_reports(connection, now) + publish_weekly_reports(connection, now)

    @staticmethod
    def paused(connection: Connection) -> bool:
        row = connection.execute(
            text("SELECT paused,stop_token FROM fao.grok_operator_control WHERE singleton FOR UPDATE")
        ).first()
        return bool(row and (row.paused or row.stop_token is not None))

    def publish_context(self, connection: Connection, snapshot: MarketSnapshot, now: datetime) -> None:
        if (
            snapshot.intended_purpose is not SnapshotPurpose.EXECUTION
            or snapshot.dataset_manifest.quality.level is not DataQualityLevel.Q4_EXECUTION
            or snapshot.eligible_for(SnapshotPurpose.EXECUTION) is not None
        ):
            raise OperatorError("SNAPSHOT_INELIGIBLE", "snapshot failed deterministic execution gate")
        observation = snapshot.active_observations[-1]
        if observation.bid_price is None or observation.ask_price is None:
            raise OperatorError("SNAPSHOT_INELIGIBLE", "operator context requires a two-sided quote")
        payload = {
            "snapshot_id": str(snapshot.snapshot_id),
            "snapshot_sha256": snapshot.expected_content_sha256,
            "as_of": _timestamp(snapshot.as_of.value),
            "expires_at": _timestamp(snapshot.as_of.value + timedelta(seconds=30)),
            "instrument": snapshot.rule_resolution.rule.instrument.reference_id,
            "trading_date": snapshot.trading_date_resolution.trading_date.value.isoformat(),
            "bid_price": str(observation.bid_price.amount),
            "ask_price": str(observation.ask_price.amount),
            "bid_size": None if observation.bid_size is None else str(observation.bid_size.amount),
            "ask_size": None if observation.ask_size is None else str(observation.ask_size.amount),
            "quality": DataQualityLevel.Q4_EXECUTION.value,
            "source_ref": str(snapshot_artifact_ref(snapshot).artifact_id),
            "execution_authority": False,
        }
        connection.execute(
            text("""INSERT INTO fao.grok_operator_context
            (singleton,snapshot_id,snapshot_sha256,payload,published_at)
            VALUES (TRUE,:id,:sha,CAST(:payload AS jsonb),:now)
            ON CONFLICT (singleton) DO UPDATE SET snapshot_id=:id,snapshot_sha256=:sha,
                payload=CAST(:payload AS jsonb),published_at=:now"""),
            {
                "id": snapshot.snapshot_id.value,
                "sha": snapshot.expected_content_sha256,
                "payload": _json(payload),
                "now": now,
            },
        )
        connection.execute(
            text("""INSERT INTO fao.grok_operator_context_by_instrument
            (instrument,snapshot_id,snapshot_sha256,payload,as_of,published_at)
            VALUES (:instrument,:id,:sha,CAST(:payload AS jsonb),:as_of,:now)
            ON CONFLICT (instrument) DO UPDATE SET snapshot_id=EXCLUDED.snapshot_id,
                snapshot_sha256=EXCLUDED.snapshot_sha256,payload=EXCLUDED.payload,
                as_of=EXCLUDED.as_of,published_at=EXCLUDED.published_at
            WHERE fao.grok_operator_context_by_instrument.as_of<=EXCLUDED.as_of"""),
            {
                "instrument": payload["instrument"],
                "id": snapshot.snapshot_id.value,
                "sha": snapshot.expected_content_sha256,
                "payload": _json(payload),
                "as_of": snapshot.as_of.value,
                "now": now,
            },
        )
        connection.execute(
            text("""INSERT INTO fao.grok_operator_mark
            (instrument,snapshot_id,bid_price,ask_price,as_of,updated_at)
            VALUES (:instrument,:id,:bid,:ask,:as_of,:now)
            ON CONFLICT (instrument) DO UPDATE SET snapshot_id=:id,bid_price=:bid,ask_price=:ask,
                as_of=:as_of,updated_at=:now WHERE fao.grok_operator_mark.as_of<=:as_of"""),
            {
                "instrument": payload["instrument"],
                "id": snapshot.snapshot_id.value,
                "bid": observation.bid_price.amount,
                "ask": observation.ask_price.amount,
                "as_of": snapshot.as_of.value,
                "now": now,
            },
        )
        from futures_agent_os.decision.producer_fence import legacy_research_enabled

        if not legacy_research_enabled(connection):
            return
        bucket = int(now.timestamp()) // 300
        key = f"research-context:{payload['instrument']}:{bucket}"
        work_id = EntityId.deterministic("agent_work_task", key)
        connection.execute(
            text("""INSERT INTO fao.grok_operator_work
                (work_id,dedupe_key,kind,status,payload,due_at,expires_at,created_at,updated_at)
                VALUES (:id,:key,'RESEARCH_CONTEXT','PENDING',CAST(:payload AS jsonb),:now,:expires,:now,:now)
                ON CONFLICT (dedupe_key) DO UPDATE SET status='PENDING',
                    payload=EXCLUDED.payload,due_at=EXCLUDED.due_at,
                    expires_at=EXCLUDED.expires_at,claim_request_id=NULL,lease_until=NULL,
                    updated_at=EXCLUDED.updated_at
                WHERE fao.grok_operator_work.status IN ('PENDING','EXPIRED')"""),
            {
                "id": work_id.value,
                "key": key,
                "payload": _json(payload),
                "now": now,
                "expires": snapshot.as_of.value + timedelta(seconds=30),
            },
        )

    def publish_fill_tasks(self, connection: Connection, fills: tuple[Fill, ...], now: datetime) -> None:
        for fill in fills:
            source = connection.execute(
                text("SELECT source_ref FROM fao.grok_simulation_order WHERE order_id=:id"),
                {"id": fill.order_id.value},
            ).scalar_one()
            if source != "local-simulation:protection":
                continue
            fill_id = fill.fill_id
            episode = _public_episode(_episode_context(connection, fill_id))
            key = f"review:{fill_id.value}"
            work_id = EntityId.deterministic("agent_work_task", key)
            connection.execute(
                text("""INSERT INTO fao.grok_operator_work
                    (work_id,dedupe_key,kind,status,payload,due_at,created_at,updated_at)
                    VALUES (:id,:key,'TRADE_REVIEW','PENDING',CAST(:payload AS jsonb),:now,:now,:now)
                    ON CONFLICT (dedupe_key) DO NOTHING"""),
                {
                    "id": work_id.value,
                    "key": key,
                    "payload": _json(
                        {
                            "fill_id": str(fill_id),
                            "episode_id": episode.get("episode_id"),
                            "episode_ready": episode["ready"],
                            "missing": episode["missing"],
                        }
                    ),
                    "now": now,
                },
            )

    def process_pending(self, connection: Connection, *, now: datetime | None = None, limit: int = 32) -> int:
        if limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        current = now or datetime.now(UTC)
        rows = (
            connection.execute(
                text("""SELECT request_id,command,payload
            FROM fao.grok_operator_command WHERE status='PENDING'
            ORDER BY submitted_at,request_id FOR UPDATE SKIP LOCKED LIMIT :limit"""),
                {"limit": limit},
            )
            .mappings()
            .all()
        )
        processed = 0
        for row in rows:
            request_id = row["request_id"]
            try:
                with connection.begin_nested():
                    result = self._execute(connection, row["command"], row["payload"], request_id, current)
                status, error_code = "COMPLETED", None
            except OperatorError as exc:
                result, status, error_code = {"message": str(exc)}, "FAILED", exc.code
            except (ValueError, TypeError, InvalidOperation) as exc:
                result, status, error_code = {"message": str(exc)}, "FAILED", "INVALID_PROPOSAL"
            # Unexpected persistence failures propagate and roll back the entire
            # transaction; the command remains PENDING for service recovery.
            connection.execute(
                text("""UPDATE fao.grok_operator_command SET status=:status,
                processed_at=:now,error_code=:error,result=CAST(:result AS jsonb)
                WHERE request_id=:request AND status='PENDING'"""),
                {"status": status, "now": current, "error": error_code, "result": _json(result), "request": request_id},
            )
            connection.execute(
                text("""UPDATE fao.grok_operator_task SET status=:status,updated_at=:now
                WHERE request_id=:request"""),
                {"status": status, "now": current, "request": request_id},
            )
            task = EntityId.deterministic("operator_task", request_id)
            event = EntityId.deterministic("operator_event", request_id)
            connection.execute(
                text("""INSERT INTO fao.grok_operator_outbox
                (event_id,task_id,event_type,payload,created_at)
                VALUES (:event,:task,:type,CAST(:payload AS jsonb),:now)
                ON CONFLICT (task_id) DO NOTHING"""),
                {
                    "event": event.value,
                    "task": task.value,
                    "type": status,
                    "payload": _json(
                        {"request_id": request_id, "status": status, "error_code": error_code, "result": result}
                    ),
                    "now": current,
                },
            )
            processed += 1
        return processed

    def _execute(
        self, connection: Connection, command: str, payload: dict[str, Any], request_id: str, now: datetime
    ) -> dict[str, Any]:
        if command == "tasks.claim":
            return self._claim_work(connection, payload, request_id, now)
        if command == "market.resolve-source-replacement":
            return self._resolve_source_replacement(connection, payload)
        if command == "routine.checkin":
            return self._routine_checkin(connection, payload, request_id, now)
        if command in {"tasks.complete", "tasks.fail"}:
            return self._finish_work(connection, command, payload, request_id, now)
        if command == "account.init":
            account_id = EntityId.deterministic("simulation_account", "grok-fixed-account-v1")
            state = self.simulation.initialize(
                connection, account_id, RecordedAt.from_datetime(now), ContinuousSimulationConfig()
            )
            return {
                "account_id": str(state.account_id),
                "cash": str(state.cash),
                "initial_cash": str(state.initial_cash),
                "initialized_once": True,
            }
        if command in {"pause", "resume"}:
            paused = command == "pause"
            if not paused:
                control = connection.execute(
                    text("SELECT stop_token FROM fao.grok_operator_control WHERE singleton FOR UPDATE")
                ).first()
                if control is not None and control.stop_token is not None:
                    raise OperatorError(
                        "SERVICE_STOP_IN_PROGRESS", "service stop fence must be cleared by service start"
                    )
            connection.execute(
                text("""INSERT INTO fao.grok_operator_control
                (singleton,paused,updated_at,request_id) VALUES (TRUE,:paused,:now,:request)
                ON CONFLICT (singleton) DO UPDATE SET paused=:paused,updated_at=:now,request_id=:request"""),
                {"paused": paused, "now": now, "request": request_id},
            )
            return {"paused": paused, "effective_at": _timestamp(now)}
        if command == "proposal.submit":
            from futures_agent_os.decision.producer_fence import (
                available,
                lock_account,
                require_producer,
                LEGACY_PRODUCER,
            )

            if available(connection):
                account = connection.execute(
                    text("SELECT account_id FROM fao.grok_simulation_account WHERE singleton")
                ).scalar_one_or_none()
                if account:
                    lock_account(connection, account)
                    queued = (
                        connection.execute(
                            text("SELECT producer_claim FROM fao.grok_operator_command WHERE request_id=:request"),
                            {"request": request_id},
                        )
                        .mappings()
                        .one_or_none()
                    )
                    try:
                        require_producer(
                            connection,
                            account,
                            payload.get("strategy_version", GROK_SIM_STRATEGY_VERSION),
                            queued["producer_claim"] if queued else None,
                            route=LEGACY_PRODUCER,
                        )
                    except ValueError as error:
                        raise OperatorError("PRODUCER_FENCED", str(error)) from error
            if payload.get("action") != "NO_TRADE" and self.paused(connection):
                raise OperatorError("SIMULATION_PAUSED", "new proposals are paused")
            snapshot_id = payload.get("snapshot_id")
            snapshot = (
                self.snapshot_resolver(snapshot_id)
                if self.snapshot_resolver is not None and isinstance(snapshot_id, str)
                else self.snapshot_provider()
            )
            if snapshot is None:
                if (
                    payload.get("action") != "NO_TRADE"
                    and connection.execute(
                        text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_outage WHERE ended_at IS NULL)")
                    ).scalar_one()
                ):
                    raise OperatorError("MARKET_DISCONNECTED", "simulation feed has no live qualified snapshot")
                raise OperatorError("SNAPSHOT_UNAVAILABLE", "service has no live typed snapshot")
            if payload.get("action") != "NO_TRADE":
                healthy, reason = _market_health(connection, snapshot.rule_resolution.rule.instrument.reference_id, now)
                if not healthy:
                    raise OperatorError("MARKET_DISCONNECTED", f"simulation feed unavailable: {reason}")
            if self.constitution is None:
                raise OperatorError("RISK_POLICY_UNAVAILABLE", "service risk constitution is not configured")
            proposal = _proposal(payload, snapshot, now)
            baseline_ref = payload.get("research_baseline_ref")
            if baseline_ref is not None:
                baseline = (
                    connection.execute(
                        text("""SELECT instrument,state,activation_allowed,registered_at
                            FROM fao.grok_learning_strategy_baseline WHERE strategy_ref=:ref"""),
                        {"ref": baseline_ref},
                    )
                    .mappings()
                    .one_or_none()
                )
                if (
                    baseline is None
                    or baseline["instrument"] != snapshot.rule_resolution.rule.instrument.reference_id
                    or baseline["state"] != "REGISTERED_RESEARCH_ONLY"
                    or baseline["activation_allowed"]
                    or baseline["registered_at"] > snapshot.as_of.value
                ):
                    raise OperatorError(
                        "BASELINE_NOT_REGISTERED", "research baseline must predate this snapshot and match its contract"
                    )
            order = self.simulation.accept_proposal(
                connection,
                request_key=request_id,
                proposal=proposal,
                snapshot=snapshot,
                constitution=self.constitution,
                now=RecordedAt.from_datetime(now),
                strategy_version=payload.get("strategy_version"),
                research_baseline_ref=baseline_ref,
            )
            return {
                "decision": "NO_TRADE" if order is None else "TRADE",
                "order_id": None if order is None else str(order.order_id),
                "snapshot_id": str(snapshot.snapshot_id),
                "snapshot_sha256": snapshot.expected_content_sha256,
                "trading_date": snapshot.trading_date_resolution.trading_date.value.isoformat(),
                "proposal_direction": payload.get("direction"),
                "strategy_version": payload.get("strategy_version"),
                "research_baseline_ref": baseline_ref,
                "review_market_context": _review_market_context(snapshot),
            }
        if command == "review.submit":
            return self._submit_episode_review(connection, payload, request_id, now)
        if command == "lesson.validate":
            return self._validate_lesson(connection, payload, now)
        if command == "strategy.upgrade.propose":
            return self._propose_upgrade(connection, payload, request_id, now)
        if command == "feedback.submit":
            if set(payload) not in ({"source_ref", "feedback"}, {"source_ref", "feedback", "episode_id"}):
                raise OperatorError("INVALID_INPUT", "feedback requires source_ref, feedback, and optional episode_id")
            source_ref, feedback = payload["source_ref"], payload["feedback"]
            if (
                not isinstance(source_ref, str)
                or not source_ref.strip()
                or len(source_ref) > 256
                or not isinstance(feedback, dict)
                or set(feedback) != {"kind", "text"}
                or feedback.get("kind") not in ("CORRECTION", "PREFERENCE")
                or not isinstance(feedback.get("text"), str)
                or not feedback["text"].strip()
            ):
                raise OperatorError("INVALID_INPUT", "feedback requires a sourced correction or preference text")
            episode = None
            if "episode_id" in payload:
                episode = _entity(payload["episode_id"], "trade_episode", "INVALID_EPISODE_ID")
                if not connection.execute(
                    text("SELECT EXISTS(SELECT 1 FROM fao.grok_learning_episode WHERE episode_id=:id)"),
                    {"id": episode.value},
                ).scalar_one():
                    raise OperatorError("EPISODE_NOT_FOUND", "feedback episode does not exist")
            feedback_id = EntityId.deterministic("user_feedback", request_id)
            connection.execute(
                text("""INSERT INTO fao.grok_learning_feedback
                (feedback_id,request_id,episode_id,source_ref,feedback,content_sha256,submitted_at)
                VALUES (:id,:request,:episode,:source,CAST(:feedback AS jsonb),:sha,:now)"""),
                {
                    "id": feedback_id.value,
                    "request": request_id,
                    "episode": None if episode is None else episode.value,
                    "source": source_ref,
                    "feedback": _json(feedback),
                    "sha": canonical_sha256(feedback),
                    "now": now,
                },
            )
            return {
                "feedback_id": str(feedback_id),
                "episode_id": None if episode is None else str(episode),
                "source_kind": "USER",
                "market_fact": False,
            }
        raise OperatorError("UNKNOWN_COMMAND", "unsupported operator command")

    @staticmethod
    def _submit_episode_review(
        connection: Connection, payload: dict[str, Any], request_id: str, now: datetime
    ) -> dict[str, Any]:
        if set(payload) not in (
            {"episode_id", "fill_id", "judgment"},
            {"episode_id", "fill_id", "judgment", "claim_request_id"},
        ):
            raise OperatorError("INVALID_INPUT", "episode review requires episode_id, fill_id and judgment")
        fill = _entity(payload["fill_id"], "fill", "INVALID_FILL_ID")
        episode = _entity(payload["episode_id"], "trade_episode", "INVALID_EPISODE_ID")
        context = _episode_context(connection, fill)
        if not context["ready"]:
            raise OperatorError("EPISODE_INCOMPLETE", ",".join(context["missing"]))
        if context["episode_id"] != str(episode):
            raise OperatorError("EPISODE_MISMATCH", "review must bind the reconstructed closed episode")
        if payload["fill_id"] != context["exit_fill_ids"][-1]:
            raise OperatorError("EPISODE_MISMATCH", "review must bind the final protective exit fill")
        work = (
            connection.execute(
                text("""SELECT status,claim_request_id,lease_until FROM fao.grok_operator_work
            WHERE kind='TRADE_REVIEW' AND payload->>'fill_id'=:fill FOR UPDATE"""),
                {"fill": str(fill)},
            )
            .mappings()
            .first()
        )
        claim = payload.get("claim_request_id")
        if claim is not None and (not isinstance(claim, str) or not _REQUEST_ID.fullmatch(claim)):
            raise OperatorError("INVALID_INPUT", "claim_request_id must be a valid request ID")
        if work is not None and (
            (work["status"] == "CLAIMED" and (work["claim_request_id"] != claim or work["lease_until"] <= now))
            or (claim is not None and work["status"] != "CLAIMED")
        ):
            raise OperatorError("WORK_CLAIM_EXPIRED", "review requires the active matching work claim")
        if connection.execute(
            text("SELECT EXISTS(SELECT 1 FROM fao.grok_learning_trade_review WHERE episode_id=:id)"),
            {"id": episode.value},
        ).scalar_one():
            raise OperatorError("REVIEW_EXISTS", "episode already has a complete review")
        judgment = payload["judgment"]
        required = {
            "process_quality",
            "outcome_quality",
            "execution_quality",
            "market_path_quality",
            "findings",
            "cause_hypotheses",
            "observation",
        }
        if not isinstance(judgment, dict) or set(judgment) not in (required, required | {"lesson_candidate"}):
            raise OperatorError(
                "INVALID_INPUT", "judgment requires typed quality, findings, hypotheses and observation"
            )
        try:
            qualities = [
                ReviewQuality(judgment[key])
                for key in ("process_quality", "outcome_quality", "execution_quality", "market_path_quality")
            ]
        except (ValueError, TypeError) as exc:
            raise OperatorError("INVALID_INPUT", "review qualities must be GOOD, MIXED, POOR or UNKNOWN") from exc
        findings = judgment["findings"]
        hypotheses = judgment["cause_hypotheses"]
        observation = judgment["observation"]
        if (
            not isinstance(findings, list)
            or not findings
            or any(not isinstance(x, str) or not x.strip() for x in findings)
            or not isinstance(hypotheses, list)
            or any(not isinstance(x, str) or not x.strip() for x in hypotheses)
            or not isinstance(observation, str)
            or not observation.strip()
        ):
            raise OperatorError("INVALID_INPUT", "findings and observation must be nonempty; hypotheses may be empty")
        review = PostTradeReviewer().review(
            episode_id=str(episode),
            closed=True,
            process_quality=qualities[0],
            outcome_quality=qualities[1],
            execution_quality=qualities[2],
            market_path_quality=qualities[3],
            evidence_refs=tuple(context["source_refs"]),
            findings=tuple(findings),
            verifiable_cause_hypotheses=tuple(hypotheses),
        )
        candidate_data = judgment.get("lesson_candidate")
        reflection = PostTradeReviewer().reflect(
            review=review,
            observation=observation,
            lesson_candidate=candidate_data.get("statement") if isinstance(candidate_data, dict) else None,
        )
        candidate = None
        if candidate_data is not None:
            fields = {"statement", "evidence_requirements", "scope", "confidence", "expiry_policy", "validation_plan"}
            if (
                not isinstance(candidate_data, dict)
                or set(candidate_data) != fields
                or not isinstance(candidate_data["statement"], str)
                or not candidate_data["statement"].strip()
                or not isinstance(candidate_data["evidence_requirements"], list)
                or not isinstance(candidate_data["scope"], list)
                or context["instrument"] not in candidate_data["scope"]
                or not isinstance(candidate_data["confidence"], str)
            ):
                raise OperatorError(
                    "INVALID_INPUT", "lesson candidate requires statement, evidence, instrument scope and validation"
                )
            try:
                candidate = MemoryCurator().curate(
                    reflection,
                    candidate_id=str(EntityId.deterministic("lesson_candidate", request_id)),
                    evidence_requirements=tuple(candidate_data["evidence_requirements"]),
                    scope=tuple(candidate_data["scope"]),
                    confidence=Decimal(candidate_data["confidence"]),
                    expiry_policy=candidate_data["expiry_policy"],
                    validation_plan=candidate_data["validation_plan"],
                )
            except (ValueError, TypeError, InvalidOperation) as exc:
                raise OperatorError("INVALID_INPUT", f"invalid lesson candidate: {exc}") from exc
        _persist_episode(connection, context, now)
        review_id = EntityId.deterministic("trade_review", request_id)
        review_json = {
            "process_quality": review.process_quality.value,
            "outcome_quality": review.outcome_quality.value,
            "execution_quality": review.execution_quality.value,
            "market_path_quality": review.market_path_quality.value,
            "findings": list(review.findings),
            "cause_hypotheses": list(review.verifiable_cause_hypotheses),
            "evidence_refs": list(review.evidence_refs),
        }
        reflection_json = {
            "observation": reflection.observation,
            "lesson_candidate": reflection.lesson_candidate,
            "evidence_refs": list(reflection.evidence_refs),
        }
        connection.execute(
            text("""INSERT INTO fao.grok_learning_trade_review
            (review_id,request_id,episode_id,source_ref,trade_review,reflection,content_sha256,submitted_at)
            VALUES (:id,:request,:episode,:source,CAST(:review AS jsonb),CAST(:reflection AS jsonb),:sha,:now)"""),
            {
                "id": review_id.value,
                "request": request_id,
                "episode": episode.value,
                "source": f"operator:{request_id}",
                "review": _json(review_json),
                "reflection": _json(reflection_json),
                "sha": canonical_sha256(_json({"review": review_json, "reflection": reflection_json})),
                "now": now,
            },
        )
        if candidate is not None:
            assert isinstance(candidate_data, dict)
            connection.execute(
                text("""INSERT INTO fao.grok_learning_lesson_candidate
                (candidate_id,review_id,episode_id,instrument,candidate,content_sha256,created_at)
                VALUES (:id,:review,:episode,:instrument,CAST(:candidate AS jsonb),:sha,:now)"""),
                {
                    "id": EntityId.parse(candidate.candidate_id).value,
                    "review": review_id.value,
                    "episode": episode.value,
                    "instrument": context["instrument"],
                    "candidate": _json(candidate_data),
                    "sha": candidate.content_sha256,
                    "now": now,
                },
            )
        # Preserve the P3 task gate while keeping the typed review separately sourced.
        legacy_review = EntityId.deterministic("operator_review", request_id)
        connection.execute(
            text("""INSERT INTO fao.grok_operator_review
            (review_id,request_id,fill_id,judgment,submitted_at)
            VALUES (:id,:request,:fill,CAST(:judgment AS jsonb),:now)"""),
            {
                "id": legacy_review.value,
                "request": request_id,
                "fill": fill.value,
                "judgment": _json({"episode_id": str(episode), "trade_review_id": str(review_id)}),
                "now": now,
            },
        )
        connection.execute(
            text("""UPDATE fao.grok_operator_work SET status='COMPLETED',lease_until=NULL,
            outcome=CAST(:outcome AS jsonb),updated_at=:now
            WHERE kind='TRADE_REVIEW' AND payload->>'fill_id'=:fill
            AND status IN ('PENDING','CLAIMED','EXPIRED','FAILED')"""),
            {
                "outcome": _json({"episode_id": str(episode), "review_id": str(review_id)}),
                "now": now,
                "fill": str(fill),
            },
        )
        return {
            "episode_id": str(episode),
            "review_id": str(review_id),
            "fill_id": str(fill),
            "candidate_id": None if candidate is None else candidate.candidate_id,
            "facts_modified": False,
        }

    @staticmethod
    def _validate_lesson(connection: Connection, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        if set(payload) != {"candidate_id", "experiment_sha256"}:
            raise OperatorError("INVALID_INPUT", "validation requires candidate_id and experiment_sha256")
        candidate_id = _entity(payload["candidate_id"], "lesson_candidate", "INVALID_CANDIDATE_ID")
        digest = payload["experiment_sha256"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise OperatorError("INVALID_INPUT", "experiment_sha256 must be a lowercase SHA-256 digest")
        candidate, _ = _load_lesson_candidate(connection, candidate_id)
        experiment = (
            connection.execute(
                text("""SELECT payload,recorded_at FROM fao.grok_learning_experiment
                    WHERE content_sha256=:digest AND candidate_id=:candidate"""),
                {"digest": digest, "candidate": candidate_id.value},
            )
            .mappings()
            .one_or_none()
        )
        if experiment is None:
            raise OperatorError("EXPERIMENT_NOT_LINKED", "candidate requires an exactly linked experiment")
        if experiment["recorded_at"] > now:
            raise OperatorError("EXPERIMENT_NOT_AVAILABLE", "validation cannot use a future experiment")
        try:
            assessment = assess_linked_experiment(candidate, experiment["payload"], digest, now)
        except (ValueError, TypeError, KeyError) as exc:
            raise OperatorError("VALIDATION_INCOMPLETE", str(exc)) from exc
        validation_id = EntityId.deterministic("lesson_validation", assessment.validation.validation_id)
        content_sha256 = canonical_sha256(
            {
                "candidate": candidate.content_sha256,
                "experiment": digest,
                "verdict": assessment.verdict,
                "reasons": assessment.reason_codes,
                "sources": assessment.source_refs,
            }
        )
        connection.execute(
            text("""INSERT INTO fao.grok_learning_validation
                (validation_id,candidate_id,experiment_sha256,candidate_sha256,verdict,
                 reason_codes,source_refs,content_sha256,recorded_at)
                VALUES (:id,:candidate,:experiment,:candidate_sha,:verdict,
                        CAST(:reasons AS jsonb),CAST(:sources AS jsonb),:sha,:now)
                ON CONFLICT (candidate_id,experiment_sha256) DO NOTHING"""),
            {
                "id": validation_id.value,
                "candidate": candidate_id.value,
                "experiment": digest,
                "candidate_sha": candidate.content_sha256,
                "verdict": assessment.verdict,
                "reasons": json.dumps(assessment.reason_codes),
                "sources": json.dumps(assessment.source_refs),
                "sha": content_sha256,
                "now": now,
            },
        )
        stored = connection.execute(
            text("""SELECT content_sha256 FROM fao.grok_learning_validation
                WHERE candidate_id=:candidate AND experiment_sha256=:experiment"""),
            {"candidate": candidate_id.value, "experiment": digest},
        ).scalar_one()
        if stored != content_sha256:
            raise OperatorError("VALIDATION_CONFLICT", "stored validation differs from deterministic assessment")
        return {
            "validation_id": str(validation_id),
            "candidate_id": str(candidate_id),
            "experiment_sha256": digest,
            "verdict": assessment.verdict,
            "reason_codes": list(assessment.reason_codes),
            "source_refs": list(assessment.source_refs),
            "lesson_activated": False,
            "strategy_activated": False,
        }

    @staticmethod
    def _propose_upgrade(
        connection: Connection, payload: dict[str, Any], request_id: str, now: datetime
    ) -> dict[str, Any]:
        required = {
            "candidate_id",
            "validation_id",
            "recommendation",
            "baseline_strategy_ref",
            "config_changes",
            "rationale",
        }
        if set(payload) != required:
            raise OperatorError("INVALID_INPUT", "upgrade suggestion requires exact proposal fields")
        candidate_id = _entity(payload["candidate_id"], "lesson_candidate", "INVALID_CANDIDATE_ID")
        validation_id = _entity(payload["validation_id"], "lesson_validation", "INVALID_VALIDATION_ID")
        recommendation = payload["recommendation"]
        baseline = payload["baseline_strategy_ref"]
        changes = payload["config_changes"]
        rationale = payload["rationale"]
        if (
            not isinstance(recommendation, str)
            or recommendation not in {"PROPOSE_VERSION", "RESEARCH_MORE"}
            or not isinstance(baseline, str)
            or not re.fullmatch(r"strategy-version://[0-9a-f]{64}", baseline)
            or not isinstance(changes, dict)
            or len(changes) > 3
            or set(changes) - {"entry_threshold", "exit_threshold", "max_holding_bars"}
            or not isinstance(rationale, str)
            or not rationale.strip()
            or len(rationale) > 1000
        ):
            raise OperatorError("INVALID_INPUT", "upgrade suggestion requires a bounded declarative configuration")
        if any(not isinstance(value, str) or not _POSITIVE_DECIMAL.fullmatch(value) for value in changes.values()):
            raise OperatorError("INVALID_INPUT", "configuration values must be positive decimal strings")
        if changes.get("max_holding_bars") is not None and (
            not changes["max_holding_bars"].isdigit() or not 1 <= int(changes["max_holding_bars"]) <= 1000
        ):
            raise OperatorError("INVALID_INPUT", "max_holding_bars must be an integer from 1 to 1000")
        if any(Decimal(value) <= 0 for value in changes.values()):
            raise OperatorError("INVALID_INPUT", "configuration values must be positive")
        if (recommendation == "PROPOSE_VERSION" and not changes) or (recommendation == "RESEARCH_MORE" and changes):
            raise OperatorError("INVALID_INPUT", "recommendation and configuration changes disagree")
        validation = (
            connection.execute(
                text("""SELECT verdict,content_sha256,source_refs,reason_codes,
                    experiment_sha256,candidate_sha256 FROM fao.grok_learning_validation
                    WHERE validation_id=:id AND candidate_id=:candidate"""),
                {"id": validation_id.value, "candidate": candidate_id.value},
            )
            .mappings()
            .one_or_none()
        )
        if validation is None:
            raise OperatorError("VALIDATION_NOT_FOUND", "upgrade requires a matching durable validation")
        if recommendation == "PROPOSE_VERSION" and validation["verdict"] != "PASS":
            raise OperatorError("VALIDATION_NOT_PASSED", "version suggestion requires a passed validation")
        if recommendation == "RESEARCH_MORE" and validation["verdict"] == "PASS":
            raise OperatorError("INVALID_INPUT", "passed validation requires a version proposal")
        if recommendation == "PROPOSE_VERSION":
            registered = (
                connection.execute(
                    text("""SELECT b.experiment_sha256,b.hypothesis_ref,b.plan_ref,b.instrument,
                        b.dataset_manifest_sha256,b.source_code_ref,b.state,b.activation_allowed,
                        e.payload,e.candidate_id AS experiment_candidate_id
                        FROM fao.grok_learning_strategy_baseline b
                        JOIN fao.grok_learning_experiment e ON e.content_sha256=b.experiment_sha256
                        WHERE b.strategy_ref=:baseline AND b.experiment_sha256=:experiment"""),
                    {"baseline": baseline, "experiment": validation["experiment_sha256"]},
                )
                .mappings()
                .one_or_none()
            )
            if registered is None or registered["experiment_candidate_id"] != candidate_id.value:
                raise OperatorError(
                    "BASELINE_NOT_REGISTERED", "version proposal requires the validated experiment baseline"
                )
            experiment = registered["payload"]
            try:
                candidate, _ = _load_lesson_candidate(connection, candidate_id)
                assessment = assess_linked_experiment(candidate, experiment, validation["experiment_sha256"], now)
                expected_ref = registered_baseline_ref(experiment)
            except (ValueError, TypeError, KeyError) as exc:
                raise OperatorError("VALIDATION_INCOMPLETE", f"validated experiment cannot be replayed: {exc}") from exc
            expected_validation_sha = canonical_sha256(
                {
                    "candidate": candidate.content_sha256,
                    "experiment": validation["experiment_sha256"],
                    "verdict": assessment.verdict,
                    "reasons": assessment.reason_codes,
                    "sources": assessment.source_refs,
                }
            )
            if (
                assessment.verdict != "PASS"
                or validation["candidate_sha256"] != candidate.content_sha256
                or validation["content_sha256"] != expected_validation_sha
                or tuple(validation["reason_codes"]) != assessment.reason_codes
                or tuple(validation["source_refs"]) != assessment.source_refs
            ):
                raise OperatorError("VALIDATION_INCOMPLETE", "version proposal requires a reproducible PASS assessment")
            if (
                baseline != expected_ref
                or registered["hypothesis_ref"] != experiment["plan"]["hypothesis_ref"]
                or registered["plan_ref"]
                != f"experiment-plan://{experiment['plan']['plan_id']}/{experiment['plan']['content_sha256']}"
                or registered["instrument"] != experiment["instrument"]
                or registered["dataset_manifest_sha256"] != experiment["dataset_manifest_sha256"]
                or registered["source_code_ref"] != experiment["source_code_ref"]
                or registered["state"] != "REGISTERED_RESEARCH_ONLY"
                or registered["activation_allowed"] is not False
            ):
                raise OperatorError(
                    "BASELINE_MISMATCH", "registered baseline differs from validated research experiment"
                )
        source_refs = tuple(validation["source_refs"])
        digest = canonical_sha256(
            {
                "candidate": str(candidate_id),
                "validation": validation["content_sha256"],
                "recommendation": recommendation,
                "baseline": baseline,
                "changes": changes,
                "rationale": rationale,
                "sources": source_refs,
            }
        )
        suggestion_id = EntityId.deterministic("strategy_upgrade_suggestion", request_id)
        connection.execute(
            text("""INSERT INTO fao.grok_learning_upgrade_suggestion
                (suggestion_id,request_id,candidate_id,validation_id,recommendation,baseline_strategy_ref,
                 config_changes,rationale,source_refs,content_sha256,created_at)
                VALUES (:id,:request,:candidate,:validation,:recommendation,:baseline,
                        CAST(:changes AS jsonb),:rationale,CAST(:sources AS jsonb),:sha,:now)"""),
            {
                "id": suggestion_id.value,
                "request": request_id,
                "candidate": candidate_id.value,
                "validation": validation_id.value,
                "recommendation": recommendation,
                "baseline": baseline,
                "changes": _json(changes),
                "rationale": rationale,
                "sources": json.dumps(source_refs),
                "sha": digest,
                "now": now,
            },
        )
        return {
            "suggestion_id": str(suggestion_id),
            "recommendation": recommendation,
            "activation_allowed": False,
            "requires": ["OFFLINE_TEST", "HUMAN_APPROVAL", "INDEPENDENT_REGISTRY_ACTION", "INDEPENDENT_ACTIVATION"],
        }

    @staticmethod
    def _routine_checkin(
        connection: Connection, payload: dict[str, Any], request_id: str, now: datetime
    ) -> dict[str, Any]:
        submitted_at = connection.execute(
            text("SELECT submitted_at FROM fao.grok_operator_command WHERE request_id=:request"),
            {"request": request_id},
        ).scalar_one()
        previous = connection.execute(
            text("""SELECT max(submitted_at) FROM fao.grok_operator_routine_run
                WHERE submitted_at<=:submitted AND request_id<>:request"""),
            {"submitted": submitted_at, "request": request_id},
        ).scalar_one()
        connection.execute(
            text("""INSERT INTO fao.grok_operator_routine_run
                (request_id,submitted_at,processed_at,state_digest,notified)
                VALUES (:request,:submitted,:now,:digest,:notified)"""),
            {
                "request": request_id,
                "submitted": submitted_at,
                "now": max(now, submitted_at),
                "digest": payload["state_digest"],
                "notified": payload["notified"],
            },
        )
        return {
            "checked_in_at": _timestamp(submitted_at),
            "previous_checkin_at": None if previous is None else _timestamp(previous),
            "interval_seconds": None if previous is None else int((submitted_at - previous).total_seconds()),
            "state_digest": payload["state_digest"],
            "notified": payload["notified"],
        }

    @staticmethod
    def _claim_work(connection: Connection, payload: dict[str, Any], request_id: str, now: datetime) -> dict[str, Any]:
        from futures_agent_os.decision.producer_fence import legacy_research_enabled

        if not legacy_research_enabled(connection):
            connection.execute(
                text("""UPDATE fao.grok_operator_work SET status='EXPIRED',claim_request_id=NULL,
                lease_until=NULL,outcome='{"reason":"PRODUCER_FENCE_REVOKED"}'::jsonb,updated_at=:now
                WHERE kind='RESEARCH_CONTEXT' AND status IN ('PENDING','CLAIMED')"""),
                {"now": now},
            )
        skipped = connection.execute(
            text("""UPDATE fao.grok_operator_work SET status='EXPIRED',lease_until=NULL,updated_at=:now
                WHERE status IN ('PENDING','CLAIMED') AND (
                    expires_at<=:now OR
                    (kind='RESEARCH_CONTEXT' AND (payload->>'expires_at')::timestamptz<=:now))"""),
            {"now": now},
        ).rowcount
        connection.execute(
            text("""UPDATE fao.grok_operator_work SET status='PENDING',claim_request_id=NULL,
                lease_until=NULL,updated_at=:now WHERE status='CLAIMED' AND lease_until<=:now"""),
            {"now": now},
        )
        kind = payload.get("kind")
        row = (
            connection.execute(
                text(claimable_order_sql(kind is not None) + " FOR UPDATE OF w SKIP LOCKED LIMIT 1"),
                {"now": now} if kind is None else {"now": now, "kind": kind},
            )
            .mappings()
            .first()
        )
        if row is None:
            blocked = connection.execute(
                text(f"""SELECT EXISTS(SELECT 1 FROM fao.grok_operator_work w
                    WHERE w.kind IN ({REPORT_KINDS_SQL}) AND w.status='PENDING' AND w.due_at<=:now
                    AND {EARLIER_READY_REVIEW_SQL}
                    AND (CAST(:kind AS text) IS NULL OR w.kind=CAST(:kind AS text)))"""),
                {"now": now, "kind": kind},
            ).scalar_one()
            return {
                "work": None,
                "claimed_at": _timestamp(now),
                "skipped_expired": skipped,
                "blocked_by": "EARLIER_TRADE_REVIEW" if blocked else None,
            }
        lease = now + timedelta(minutes=10)
        connection.execute(
            text("""UPDATE fao.grok_operator_work SET status='CLAIMED',claim_request_id=:request,
                lease_until=:lease,updated_at=:now WHERE work_id=:id"""),
            {"request": request_id, "lease": lease, "now": now, "id": row["work_id"]},
        )
        return {
            "work": {
                "work_id": str(EntityId("agent_work_task", row["work_id"])),
                "kind": row["kind"],
                "payload": row["payload"],
                "due_at": _timestamp(row["due_at"]),
                "expires_at": None if row["expires_at"] is None else _timestamp(row["expires_at"]),
                "claim_request_id": request_id,
                "lease_until": _timestamp(lease),
            },
            "skipped_expired": skipped,
        }

    @staticmethod
    def _finish_work(
        connection: Connection, command: str, payload: dict[str, Any], request_id: str, now: datetime
    ) -> dict[str, Any]:
        try:
            work_id = EntityId.parse(payload["work_id"])
            if work_id.namespace != "agent_work_task":
                raise ValueError("wrong work namespace")
        except (ValueError, TypeError, KeyError) as exc:
            raise OperatorError("INVALID_WORK_ID", "work_id must be a canonical agent_work_task ID") from exc
        claim_request_id = payload["claim_request_id"]
        outcome = payload["outcome"]
        if not isinstance(claim_request_id, str) or not _REQUEST_ID.fullmatch(claim_request_id):
            raise OperatorError("INVALID_INPUT", "claim_request_id must match the active claim")
        if not isinstance(outcome, dict) or not outcome:
            raise OperatorError("INVALID_INPUT", "outcome must be a nonempty JSON object")
        row = (
            connection.execute(
                text("""SELECT status,claim_request_id,lease_until,kind,payload FROM fao.grok_operator_work
                WHERE work_id=:id FOR UPDATE"""),
                {"id": work_id.value},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise OperatorError("WORK_NOT_FOUND", "unknown Bot work item")
        if row["status"] != "CLAIMED" or row["claim_request_id"] != claim_request_id or row["lease_until"] <= now:
            raise OperatorError("WORK_CLAIM_EXPIRED", "work must have an active matching claim")
        if command == "tasks.complete" and row["kind"] == "RESEARCH_CONTEXT":
            proposal_request_id = outcome.get("proposal_request_id")
            if not isinstance(proposal_request_id, str) or not _REQUEST_ID.fullmatch(proposal_request_id):
                raise OperatorError("PROPOSAL_REQUIRED", "research completion needs a proposal_request_id")
            claim = (
                connection.execute(
                    text("""SELECT status,submitted_at,processed_at,result FROM fao.grok_operator_command
                    WHERE request_id=:request AND command='tasks.claim'"""),
                    {"request": claim_request_id},
                )
                .mappings()
                .one_or_none()
            )
            completion_submitted_at = connection.execute(
                text("SELECT submitted_at FROM fao.grok_operator_command WHERE request_id=:request"),
                {"request": request_id},
            ).scalar_one()
            proposal = (
                connection.execute(
                    text("""SELECT c.status,c.payload,c.result,c.submitted_at,c.processed_at,
                        d.snapshot_sha256,d.decision,d.order_id
                    FROM fao.grok_operator_command c
                    LEFT JOIN fao.grok_simulation_decision d ON d.request_key=c.request_id
                    WHERE c.request_id=:request AND c.command='proposal.submit'
                    FOR UPDATE OF c"""),
                    {"request": proposal_request_id},
                )
                .mappings()
                .one_or_none()
            )
            work_context = row["payload"]
            if (
                claim is None
                or claim["status"] != "COMPLETED"
                or not isinstance(claim["result"], dict)
                or (claim["result"].get("work") or {}).get("work_id") != str(work_id)
                or proposal is None
                or proposal["status"] != "COMPLETED"
                or proposal["processed_at"] is None
                or not (claim["processed_at"] <= proposal["submitted_at"] <= completion_submitted_at)
                or proposal["processed_at"] > completion_submitted_at
                or proposal["submitted_at"] > row["lease_until"]
                or not isinstance(proposal["result"], dict)
                or proposal["result"].get("decision") not in ("TRADE", "NO_TRADE")
                or proposal["decision"] not in ("TRADE", "NO_TRADE", "DEFER")
                or proposal["result"].get("decision") != ("TRADE" if proposal["decision"] == "TRADE" else "NO_TRADE")
                or proposal["result"].get("order_id")
                != (None if proposal["order_id"] is None else str(EntityId("order", proposal["order_id"])))
                or proposal["payload"].get("snapshot_id") != proposal["result"].get("snapshot_id")
                or proposal["payload"].get("snapshot_sha256") != proposal["snapshot_sha256"]
                or proposal["result"].get("snapshot_sha256") != proposal["snapshot_sha256"]
                or proposal["result"].get("review_market_context", {}).get("instrument")
                != work_context.get("instrument")
                or not isinstance(work_context.get("trading_date"), str)
                or proposal["result"].get("trading_date") != work_context.get("trading_date")
            ):
                raise OperatorError(
                    "PROPOSAL_REQUIRED", "research completion requires a persisted decision for this claim and contract"
                )
            reused = connection.execute(
                text("""SELECT EXISTS(SELECT 1 FROM fao.grok_operator_work
                    WHERE kind='RESEARCH_CONTEXT' AND status='COMPLETED' AND work_id<>:work
                    AND outcome->>'proposal_request_id'=:proposal)"""),
                {"work": work_id.value, "proposal": proposal_request_id},
            ).scalar_one()
            if reused:
                raise OperatorError(
                    "PROPOSAL_ALREADY_USED", "proposal decision already completed another research item"
                )
        if command == "tasks.complete" and row["kind"] == "TRADE_REVIEW":
            fill_text = row["payload"].get("fill_id")
            if (
                not isinstance(fill_text, str)
                or not connection.execute(
                    text("""SELECT EXISTS(SELECT 1 FROM fao.grok_learning_trade_review r
                        JOIN fao.grok_learning_episode e USING (episode_id)
                        WHERE e.exit_fill_ids->>-1=:fill)"""),
                    {"fill": fill_text},
                ).scalar_one()
            ):
                raise OperatorError("REVIEW_REQUIRED", "submit the closed episode review before completing review work")
        if command == "tasks.complete" and row["kind"] in ("DAILY_REPORT", "STRATEGY_COMPARISON"):
            if row["kind"] == "DAILY_REPORT":
                lookup = (
                    "SELECT report_sha256 FROM fao.grok_operator_daily_report WHERE trading_date=CAST(:day AS date)"
                )
                day = row["payload"].get("trading_date")
            else:
                lookup = (
                    "SELECT report_sha256 FROM fao.grok_operator_weekly_report WHERE week_ending=CAST(:day AS date)"
                )
                day = row["payload"].get("week_ending")
            stored = connection.execute(text(lookup), {"day": day}).scalar_one_or_none()
            if stored is None or outcome.get("report_sha256") != stored:
                raise OperatorError("REPORT_DIGEST_MISMATCH", "acknowledge the exact frozen report digest")
            summary = outcome.get("summary")
            if not isinstance(summary, str) or not summary.strip() or len(summary) > 4000:
                raise OperatorError("INVALID_INPUT", "report acknowledgement needs a 1-4000 character summary")
        status = "COMPLETED" if command == "tasks.complete" else "FAILED"
        connection.execute(
            text("""UPDATE fao.grok_operator_work SET status=:status,lease_until=NULL,
                outcome=CAST(:outcome AS jsonb),updated_at=:now WHERE work_id=:id"""),
            {"status": status, "outcome": _json(outcome), "now": now, "id": work_id.value},
        )
        return {"work_id": str(work_id), "status": status, "completed_at": _timestamp(now)}


def _positive_decimal(value: object, field: str) -> Decimal:
    if not isinstance(value, str) or not _POSITIVE_DECIMAL.fullmatch(value):
        raise OperatorError("INVALID_INPUT", f"{field} must be a decimal string")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise OperatorError("INVALID_INPUT", f"{field} must be a decimal string") from exc
    if not result.is_finite() or result <= 0:
        raise OperatorError("INVALID_INPUT", f"{field} must be positive and finite")
    return result


def _proposal(payload: dict[str, Any], snapshot: MarketSnapshot, now: datetime) -> StrategyAgentResult:
    action = payload.get("action")
    required_open = {
        "snapshot_id",
        "snapshot_sha256",
        "action",
        "direction",
        "strategy_version",
        "thesis",
        "invalidation",
        "target_risk",
        "exit_intent",
        "stop_condition",
        "max_loss",
        "target_exposure",
    }
    required_no_trade = {"snapshot_id", "snapshot_sha256", "action", "reason"}
    if set(payload) != (required_no_trade if action == "NO_TRADE" else required_open) and not (
        action == "OPEN" and set(payload) == required_open | {"research_baseline_ref"}
    ):
        raise OperatorError("INVALID_INPUT", "proposal fields do not match grok-operator-v1 draft schema")
    if (
        payload["snapshot_id"] != str(snapshot.snapshot_id)
        or payload["snapshot_sha256"] != snapshot.expected_content_sha256
    ):
        raise OperatorError("SNAPSHOT_MISMATCH", "proposal must bind the current typed snapshot")
    if action not in {"OPEN", "NO_TRADE"}:
        raise OperatorError("UNSUPPORTED_ACTION", "current owner proposal route supports OPEN only")
    if (
        snapshot.intended_purpose is not SnapshotPurpose.EXECUTION
        or snapshot.dataset_manifest.quality.level is not DataQualityLevel.Q4_EXECUTION
        or snapshot.eligible_for(SnapshotPurpose.EXECUTION) is not None
    ):
        raise OperatorError("SNAPSHOT_INELIGIBLE", "proposal snapshot failed execution gate")
    if now > snapshot.as_of.value + timedelta(seconds=30):
        raise OperatorError("SNAPSHOT_STALE", "proposal snapshot is older than 30 seconds")
    source = snapshot_artifact_ref(snapshot)
    if action == "NO_TRADE":
        reason = payload["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise OperatorError("INVALID_INPUT", "NO_TRADE requires a nonempty reason")
        candidate = StrategyCandidate(
            thesis=reason,
            invalidation="fresh eligible snapshot required before reconsideration",
            evidence=(str(source.artifact_id),),
            target_risk="0",
            exit_intent="no opening order",
            decision=StrategyDecision.NO_TRADE,
            target_exposure=Decimal("0"),
        )
        return StrategyAgentResult(
            candidate,
            None,
            (source,),
            snapshot.as_of,
            RecordedAt.from_datetime(snapshot.as_of.value + timedelta(seconds=30)),
        )
    if payload["direction"] not in ("LONG", "SHORT") or type(payload["direction"]) is not str:
        raise OperatorError("INVALID_INPUT", "OPEN requires LONG or SHORT direction")
    if payload["strategy_version"] != GROK_SIM_STRATEGY_VERSION:
        raise OperatorError("STRATEGY_VERSION_UNAVAILABLE", "OPEN requires a governed simulation strategy version")
    baseline_ref = payload.get("research_baseline_ref")
    if "research_baseline_ref" in payload and (
        not isinstance(baseline_ref, str) or not re.fullmatch(r"strategy-version://[0-9a-f]{64}", baseline_ref)
    ):
        raise OperatorError("INVALID_INPUT", "research_baseline_ref must be a canonical registered baseline reference")
    draft = TradePlanDraft(
        instrument=snapshot.rule_resolution.rule.instrument.reference_id,
        direction=payload["direction"],
        thesis=payload["thesis"],
        invalidation=payload["invalidation"],
        evidence=(str(source.artifact_id),),
        target_risk=str(_positive_decimal(payload["target_risk"], "target_risk")),
        exit_intent=payload["exit_intent"],
        entry_intent="open at owner-computed side quote",
        protection_intent=ProtectionIntent(
            payload["stop_condition"], str(_positive_decimal(payload["max_loss"], "max_loss"))
        ),
        target_exposure=_positive_decimal(payload["target_exposure"], "target_exposure"),
    )
    return StrategyAgentResult(
        None,
        draft,
        (source,),
        snapshot.as_of,
        RecordedAt.from_datetime(snapshot.as_of.value + timedelta(seconds=30)),
    )


__all__ = ["PROTOCOL_VERSION", "OperatorError", "OperatorPort", "OperatorProcessor"]
