"""ARCH-003 versioned read-only Main delegation and bounded specialist subgraph.

All model products are proposals. No owner/order port exists. Profiles are
qualified against this exact prompt/schema and explicitly activated for SHADOW.
The existing ARCH-002 source, checkpoint, fencing and outbox remain authoritative.
"""

from __future__ import annotations

from .arch_model_budget import (
    TOTAL_TOKEN_CAP,
    CURRENT_TOTAL_TOKEN_CAP,
    SYNTHESIS_TOTAL_TOKEN_CAP,
    STRATEGY_TOTAL_TOKEN_CAP,
    SPECIALIST_AGGREGATE_TOKEN_CAP,
    GRAPH_AGGREGATE_TOKEN_CAP,
    model_budget_policy,
    token_budget_warnings,
)

from futures_agent_os.adapters.provider_environment import (
    VERSION as ENVIRONMENT_VERSION,
    empty_tool_environment_binding,
)

import json
import subprocess
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import UUID
from typing import Any, Mapping, Protocol, cast

from sqlalchemy import Engine, text

from futures_agent_os.adapters.codex_app_server import AvailabilityIssue, known_availability
from futures_agent_os.shared_kernel import EntityId, RecordedAt, SchemaVersion
from .registry_activation import activation_is_current
from .runner_identity import RuntimeBindingError, runner_identity
from .stage_timing import StageTiming
from .arch_shadow import ModelTransport, canonical, digest, utc
from .catalog import AgentRoleId, V3_CATALOG_VERSION, definition_for
from .contracts import ArtifactClaim, ArtifactKind, ArtifactRef, StructuredArtifact
from .strategy_agent import ProtectionIntent, StrategyCandidate
from .v3_durable import StageCommand, TriggerOrigin, WorkflowStage
from .v3_parallel import (
    CollaborationBudget,
    CollaborationPlan,
    CollaborationTask,
    ParallelTaskStatus,
    SpecialistOutput,
    SpecialistTaskLimit,
    StructuredClaim,
    StructuredParallelOrchestrator,
)

VERSION = "arch-003.expert-shadow.v1"
LEARNING_VERSION = "arch-005.learning-consumer.v1"
MAIN_ROLES = {"main_select", "main_synthesize"}
LEARNING_ROLES = MAIN_ROLES | {"strategy"}
DATA_ROLES = MAIN_ROLES | {"strategy", "market_regime", "research"}
KINDS = {
    "market_regime": ArtifactKind.MARKET_STATE_ASSESSMENT,
    "research": ArtifactKind.EVIDENCE_SYNTHESIS,
    "strategy": ArtifactKind.STRATEGY_CANDIDATE,
    "pre_trade_critic": ArtifactKind.PRE_TRADE_CRITIQUE,
    "portfolio": ArtifactKind.PORTFOLIO_PROPOSAL,
    "risk_analyst": ArtifactKind.RISK_ASSESSMENT,
    "execution_advisor": ArtifactKind.EXECUTION_RECOMMENDATION,
}
REQUIRED = tuple(key for key in KINDS if key != "execution_advisor")
MISSIONS = {
    "main_select": "Select the smallest sufficient roles. CANDIDATE means a potential trade and requires all six core specialists. This role never invokes an owner or grants execution permission. A CANDIDATE is a proposal only; downstream runtime may forward it only through a separately qualified full-plan phase, mandatory independent reviews, and the canonical deterministic owner under its own current authority.",
    "main_synthesize": "Consume every supplied expert artifact and conflict. Cite expert artifact IDs. Never impersonate missing specialists or override blockers. Produce a research-only decision.",
    "market_regime": "Assess market state and alternatives, transition risk; do not choose buy/sell or calculate statistics.",
    "research": "Propose falsifiable hypotheses, known/unknown evidence and minimum experiments. Do not activate strategies.",
    "strategy": "Propose entry, exit, thesis, invalidation and protection intentions from evidence; never final quantity/orders. DEFER if required OHLCV, volume or open_interest is missing.",
    "pre_trade_critic": "Independently challenge the strategy artifact for leakage, costs, concentration, robustness and counter-evidence. HIGH severity or DEFER blocks potential trading. This is mandatory pre-trade critique, not optional research critique.",
    "portfolio": "Use only supplied owner portfolio facts to explain concentration and target exposure. Missing portfolio facts require DEFER. Never calculate balances or order quantity.",
    "risk_analyst": "Use owner risk facts and portfolio proposal to explain tail and model risk. Missing risk facts require DEFER. You cannot authorize or replace the risk engine.",
    "execution_advisor": "Compare registered execution methods and costs only. Never route orders or change protection.",
}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "decision": {"type": "string", "enum": ["NO_TRADE", "DEFER", "CANDIDATE"]},
        "summary": {"type": "string", "minLength": 1, "maxLength": 2000},
        "roles": {"type": "array", "items": {"type": "string", "enum": list(KINDS)}, "maxItems": 7},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
        "counter_evidence_refs": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
        "unknowns": {"type": "array", "items": {"type": "string"}, "maxItems": 16},
        "warnings": {"type": "array", "items": {"type": "string"}, "maxItems": 16},
        "confidence": {"type": "string", "enum": ["0", "0.25", "0.5", "0.75", "1"]},
        "severity": {"type": "string", "enum": ["NONE", "LOW", "HIGH"]},
        "claims": {
            "type": "array",
            "maxItems": 16,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    key: {"type": "string", "minLength": 1, "maxLength": 200} for key in ("subject", "value", "scope")
                },
                "required": ["subject", "value", "scope"],
            },
        },
    },
    "required": [
        "decision",
        "summary",
        "roles",
        "evidence_refs",
        "counter_evidence_refs",
        "unknowns",
        "warnings",
        "confidence",
        "severity",
        "claims",
    ],
}


def _binding_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            **{
                key: {"type": "string", "minLength": 1}
                for key in ("hypothesis_ref", "strategy_ref", "strategy_version", "horizon")
            },
            "scope": {
                "type": "object",
                "additionalProperties": False,
                "properties": {key: {"type": "string", "minLength": 1} for key in ("instrument", "decision_scope")},
                "required": ["instrument", "decision_scope"],
            },
        },
        "required": ["hypothesis_ref", "strategy_ref", "strategy_version", "scope", "horizon"],
    }


def schema(role: str) -> dict[str, Any]:
    result = json.loads(canonical(SCHEMA))
    if role in MAIN_ROLES:
        for key in ("evidence_refs", "counter_evidence_refs"):
            result["properties"][key]["maxItems"] = 132
        result["properties"]["research_binding"] = {"anyOf": [_binding_schema(), {"type": "null"}]}
        result["properties"]["learning_consumption"] = {
            "type": "array",
            "maxItems": 100,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "result_ref": {"type": "string", "minLength": 1},
                    "disposition": {"type": "string", "enum": ["KEEP", "CHANGE", "OUT_OF_SCOPE"]},
                    "reason": {"type": "string", "minLength": 1, "maxLength": 2000},
                },
                "required": ["result_ref", "disposition", "reason"],
            },
        }
        result["required"].extend(["research_binding", "learning_consumption"])
    if role == "strategy":
        result["properties"]["research_binding"] = {"anyOf": [_binding_schema(), {"type": "null"}]}
        result["required"].append("research_binding")
        fields = ("thesis", "invalidation", "target_risk", "exit_intent", "stop_condition", "max_loss")
        result["properties"]["strategy_intent"] = {
            "type": "object",
            "additionalProperties": False,
            "properties": {key: {"type": "string", "maxLength": 1000} for key in fields},
            "required": list(fields),
        }
        result["required"].append("strategy_intent")
    if role == "pre_trade_critic":
        result["properties"]["critic_verdict"] = {"type": "string", "enum": ["PASS", "REVISE", "REJECT", "DEFER"]}
        result["required"].append("critic_verdict")
    return result


def prompt(role: str, revision: int = 4) -> str:
    learning = (
        f" {LEARNING_VERSION}. For Main return research_binding for the exact hypothesis being considered "
        "(or null when no hypothesis), and learning_consumption covering EACH supplied learning_inputs result_ref. "
        "If snapshot.research_binding is supplied it fixes the target; copy it exactly. "
        "Compare hypothesis_ref, strategy_ref, strategy_version, scope instrument AND decision_scope, and horizon "
        "exactly. OUT_OF_SCOPE requires a different target binding; explain that difference and keep the baseline "
        "judgment for that target. Matching results require KEEP or CHANGE with a substantive explanation of how "
        "the experimental evidence maintains or changes the judgment. Cite each result_ref in evidence_refs or "
        "counter_evidence_refs. A matching REJECT is a negative research baseline for only that hypothesis: "
        "do not repeat it as a supported trading CANDIDATE; use NO_TRADE or DEFER, optionally propose new research. "
        "KEEP is allowed if the existing NO_TRADE/DEFER judgment already agrees with the rejection. "
        "A result never activates a strategy, model, lesson or default memory; governance limitations remain binding. "
        "Recorded_at must be no later than snapshot_at. Empty learning_inputs means an empty consumption list."
        if role in MAIN_ROLES
        else (
            f" {LEARNING_VERSION}. Return research_binding exactly equal to selected_research_binding from Main. "
            "CANDIDATE requires a complete non-null exact hypothesis/strategy/version/scope/horizon binding. "
            "If no selected binding is available, DEFER with a null research_binding; never invent a different target."
            if role == "strategy"
            else ""
        )
    )
    trade_review = (
        " When snapshot.trade_review_inputs is present, read EACH supplied closed-trade review and its owner "
        "fills/ledger. Cite every review_ref in evidence_refs or counter_evidence_refs, and explain in your "
        "summary how these actual prior trades affect this judgment and what still needs research. "
        "These reviews never prove strategy performance, activate a strategy, or replace current risk checks. "
        "Preserve their source_decision_scope and account/instrument limits."
        if revision >= 5 and role in MAIN_ROLES
        else ""
    )
    applicability = (
        " arch008-strategy-data/1. strategy_data_registry contains only locally configured data contracts, "
        "not strategy activation or performance proof. Select only an exact registered binding for a potential "
        "candidate; otherwise report NO_TRADE/DEFER and explicit NO_ELIGIBLE_CANDIDATE. Missing data in an "
        "unrelated background experiment does not block this candidate. Bound experiment gaps still block it. "
        "Strategy requirements and required_roles come only from deterministic strategy_data_assessment; "
        "never invent an empty requirement, change a binding, claim a frozen experiment passed, or skip "
        "Strategy/independent Pre-trade Critic/Portfolio/Risk/full-plan/owner review. Distinguish current quote "
        "analysis from the frozen persistence experiment and full tick opportunity/exit replay. "
        "Background Research runs independently of Regime unless its selected strategy contract requires it. "
        "Background DEFER/failure stays visible but only applicable required-role opinions gate the candidate. "
        "Quote samples are latest observations per minute, not the frozen experiment's observation clock."
        if revision >= 6 and role in DATA_ROLES
        else ""
    )
    proposal_stage = (
        " arch008-strategy-proposal-stage/1. This Strategy turn generates a proposal BEFORE independent reviews. "
        "First assess the supplied strategy facts and, if supported, propose a complete falsifiable protected "
        "StrategyCandidate with thesis, invalidation, target risk, entry/exit rationale, stop condition and max loss. "
        "Its CANDIDATE decision is an unreviewed, non-executable proposal, not candidate_ready or permission to trade. "
        "Independent Pre-trade Critic, Portfolio and Risk run AFTER a usable Strategy proposal exists. "
        "Their absent results are expected at this stage: upstream={} or reviews not yet run are not, by themselves, "
        "reasons to DEFER or withhold an otherwise supported proposal. Do not wait for prior downstream PASS, "
        "and never invent PASS, specialist support or review references. "
        "If real directional, cost-aware entry/exit or protection support is insufficient, use NO_TRADE/DEFER "
        "and identify the concrete unsupported strategy facts or parameters; DATA_SUFFICIENT never requires CANDIDATE. "
        "A stop condition must express proposed falsifiable protection, not waiting for workflow approval. "
        "This ordering does not waive any required independent review: Critic, Portfolio and Risk still gate "
        "candidate readiness, and the separately qualified full-plan phase, its independent reviews and canonical "
        "owner JIT authorization, sizing, fresh-market/risk and protection checks still gate any simulated order."
        if revision >= 7 and role == "strategy"
        else ""
    )
    mission = MISSIONS[role]
    if revision >= 6 and role == "strategy":
        mission = "Propose protected falsifiable strategy intent. Enforce the exact trusted strategy data contract; unavailable required fields require DEFER."
    if revision >= 8 and role == "main_select":
        mission = (
            "Select the smallest sufficient roles for the exact registered binding. For scoped strategy data "
            "contracts, use their deterministic required_roles, including Strategy and independent Pre-trade "
            "Critic, Portfolio and Risk; include Regime/Research when the contract requires them. Without a "
            "scoped contract the legacy six-core-specialist requirement remains. CANDIDATE here requests "
            "investigation of a potential trade, not a completed strategy or permission to execute. "
            "This role never invokes an owner or grants execution permission."
        )
    discovery = (
        " arch008-candidate-discovery/1. Evaluate long and short hypotheses against the SAME supplied "
        "point-in-time facts, costs and counter-evidence; explain the directional discriminator or why neither "
        "direction is supported. Observed imbalance, trend or a historical price range alone does not prove "
        "future persistence, an executable exit or positive expected return. Do not require proof that a "
        "future profit target WILL be reached: a candidate is a falsifiable hypothesis for independent review. "
        "Separate observed facts, proposed parameters and uncertain outcomes. A proposed target beyond the "
        "observed range is an unverified scenario, never evidence of available profit. Do not invent statistics, "
        "win rates, liquidity, fills or backtest results. DATA_SUFFICIENT is input eligibility, never an edge "
        "or a requirement to emit CANDIDATE. NO_TRADE and DEFER remain valid; identify the concrete missing "
        "directional evidence or unsupported entry/exit/protection parameter. Never relabel an earlier decision "
        "or use hindsight, candidate quotas, or the desire for orders as evidence. "
        + (
            "For a data-eligible exact binding with a concrete directional hypothesis worth testing, select "
            "Strategy and its required reviewers so Strategy can develop or reject the proposal. Do not "
            "demand a finished StrategyCandidate, prior downstream PASS, or certainty of profit at selection. "
            "Selection never establishes candidate_ready; all applicable downstream gates remain mandatory."
            if role == "main_select"
            else "For CANDIDATE, put an explicit side, entry trigger and price/band in thesis; identify which "
            "observed facts support it and which future condition must still occur. A conditional trigger "
            "is a proposed parameter, not an observed signal or an executable order instruction. Give a "
            "structural invalidation and stop condition tied to thesis failure, an exit objective and holding "
            "deadline in exit_intent, and proposed target_risk/max_loss with spread, applicable fees and "
            "adverse-slippage assumptions distinguished from facts. Explain cost-adjusted opportunity versus "
            "loss and uncertainty using supplied cost facts; do not infer a loss budget from risk capacity "
            "or copy an arbitrary stop merely to satisfy fields. A stop trigger never guarantees its fill "
            "price or caps realized loss. If the supplied evidence cannot support these proposed parameters, "
            "return NO_TRADE/DEFER. Independent Critic, Portfolio and Risk still gate candidate readiness; "
            "the separately qualified full-plan phase and its reviews, and canonical owner JIT authorization, "
            "fresh market, sizing, risk and protection checks still gate every simulated order. No live trading."
        )
        if revision >= 8 and role in {"main_select", "strategy"}
        else ""
    )
    return (
        f"{VERSION}; catalog 1.6; role={role}. {mission} "
        "Use only supplied PIT immutable research inputs and upstream artifacts. "
        "Sampled bid/ask quotes are NOT trade bars, OHLCV, volume or open interest. "
        "Do not invent missing facts, measurements or statistics. Conclusions are inference, "
        "never business authority. Cite supplied input IDs only. State unknowns, counter-evidence, "
        "warnings and calibrated confidence. No tools, files, shell, web, MCP, skills or delegation. "
        "For strategy_intent supply thesis/invalidation/target_risk/exit_intent and stop_condition/max_loss; "
        "CANDIDATE requires a complete falsifiable protected StrategyCandidate, not an executable TradePlan. "
        + (
            "Required specialist support uses CANDIDATE; applicable NO_TRADE, DEFER, HIGH severity or Critic verdict other than PASS blocks the candidate. "
            if revision >= 6 and role in DATA_ROLES
            else "Non-blocking specialist support uses CANDIDATE; NO_TRADE, DEFER, HIGH severity or Critic verdict other than PASS blocks any potential trading candidate. "
        )
        + "No live trading. Return only the specified JSON schema."
        + learning
        + trade_review
        + applicability
        + proposal_stage
        + discovery
    )


@dataclass(frozen=True)
class ExpertProfile:
    role: str
    profile_id: str
    revision: int
    model: str
    effort: str
    runner_binary: str
    timeout_seconds: int = 15
    max_tokens: int | None = CURRENT_TOTAL_TOKEN_CAP

    def _validate_config(self) -> None:
        token_ceiling = {
            "main_synthesize": SYNTHESIS_TOTAL_TOKEN_CAP,
            "strategy": STRATEGY_TOTAL_TOKEN_CAP,
        }.get(self.role, CURRENT_TOTAL_TOKEN_CAP)
        if (
            self.role not in MISSIONS
            or not self.profile_id
            or self.revision < 1
            or self.model not in {"gpt-6.1-sol", "gpt-6.2-sol"}
            or self.effort != "low"
            or not 1 <= self.timeout_seconds <= 150
            or not (
                self.role == "main_select"
                and self.max_tokens is None
                or type(self.max_tokens) is int
                and 1 <= self.max_tokens <= token_ceiling
            )
            or not Path(self.runner_binary).is_absolute()
        ):
            raise ValueError("unsupported expert profile or budget")

    def payload(self) -> dict[str, object]:
        self._validate_config()
        return {
            "config": asdict(self),
            "provider": "codex_app_server",
            "prompt_binding": f"{LEARNING_VERSION if self.role in LEARNING_ROLES else VERSION}.{self.role}",
            "prompt_sha256": digest(prompt(self.role, self.revision)),
            "schema_binding": LEARNING_VERSION if self.role in LEARNING_ROLES else VERSION,
            "schema_sha256": digest(schema(self.role)),
            "toolset_binding": f"{VERSION}.empty.{ENVIRONMENT_VERSION}",
            "toolset_sha256": digest({"tools": [], "provider_environment": empty_tool_environment_binding()}),
            "provider_environment": empty_tool_environment_binding(),
            "model_budget_policy": model_budget_policy(self.role, self.max_tokens),
            **runner_identity(self.runner_binary),
        }


def _validate_output(value: object, allowed: set[str], role: str) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != set(schema(role)["required"]):
        raise ValueError("invalid expert schema fields")
    for key in ("decision", "confidence", "severity"):
        if value[key] not in SCHEMA["properties"][key]["enum"]:
            raise ValueError("invalid expert enum")
    if not isinstance(value["summary"], str) or not 1 <= len(value["summary"]) <= 2000:
        raise ValueError("invalid expert summary")
    for key in ("roles", "evidence_refs", "counter_evidence_refs", "unknowns", "warnings"):
        items = value[key]
        if (
            not isinstance(items, list)
            or len(items) > schema(role)["properties"][key]["maxItems"]
            or any(not isinstance(item, str) or not item.strip() or len(item) > 500 for item in items)
        ):
            raise ValueError("invalid expert list")
    if len(value["roles"]) != len(set(value["roles"])) or not set(value["roles"]) <= set(KINDS):
        raise ValueError("invalid delegation roles")
    if not value["evidence_refs"] or not set(value["evidence_refs"] + value["counter_evidence_refs"]) <= allowed:
        raise ValueError("unknown evidence reference")
    claims = value["claims"]
    if not isinstance(claims, list) or len(claims) > 16:
        raise ValueError("invalid claims")
    for claim in claims:
        if (
            not isinstance(claim, dict)
            or set(claim) != {"subject", "value", "scope"}
            or any(not isinstance(item, str) or not 1 <= len(item) <= 200 for item in claim.values())
        ):
            raise ValueError("invalid structured claim")
    if role == "pre_trade_critic" and value["critic_verdict"] not in {"PASS", "REVISE", "REJECT", "DEFER"}:
        raise ValueError("invalid pre-trade verdict")
    if role == "strategy":
        intent = value["strategy_intent"]
        fields = {"thesis", "invalidation", "target_risk", "exit_intent", "stop_condition", "max_loss"}
        if (
            not isinstance(intent, dict)
            or set(intent) != fields
            or any(not isinstance(v, str) or len(v) > 1000 for v in intent.values())
        ):
            raise ValueError("invalid strategy intent")
        if value["decision"] == "CANDIDATE":
            StrategyCandidate(
                intent["thesis"],
                intent["invalidation"],
                tuple(value["evidence_refs"]),
                intent["target_risk"],
                intent["exit_intent"],
                protection_intent=ProtectionIntent(intent["stop_condition"], intent["max_loss"]),
            )
    return value


def strategy_intent_contract_input(
    inputs: Mapping[str, object], snapshot: Mapping[str, object], execution_policy: Mapping[str, object]
) -> dict[str, object]:
    """Supply existing protection-format facts to scoped model Strategy turns only."""
    from .universe_authority import INSTRUMENTS

    result = dict(inputs)
    if (
        execution_policy.get("scope") == "TEN_CONTRACT_LOCAL_SIMULATION_ONLY"
        and snapshot.get("decision_scope") == "main-lh-i-simulation"
        and snapshot.get("instrument") in INSTRUMENTS
    ):
        result["strategy_intent_contract"] = {
            "version": "ten-simulation-strategy-intent-format/1",
            "purpose": "Existing proposal format facts; no execution authority or permission to invent values",
            "fields": ["thesis", "invalidation", "target_risk", "exit_intent", "stop_condition", "max_loss"],
            "field_type": "string",
            "candidate_max_loss": {
                "field": "strategy_intent.max_loss",
                "currency": "CNY",
                "quantity_basis": "PER_LOT",
                "format": "Finite strictly positive plain decimal string, digits with optional decimal point; no words, units, commas, exponent, NaN or Infinity",
                "meaning": "Estimated maximum loss in CNY for one lot under the proposed protection scenario",
                "support": "Use supplied contract multiplier, costs and proposed stop; never guess, default or extract an amount from prose",
            },
            "explanation_fields": ["strategy_intent.target_risk", "claims"],
            "unavailable_action": "DEFER when a supported numeric per-lot loss or protection scenario cannot be determined; never fabricate a CANDIDATE amount",
        }
    return result


def _valid_binding(value: object) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"hypothesis_ref", "strategy_ref", "strategy_version", "scope", "horizon"}
        and all(
            isinstance(value[key], str) and bool(value[key].strip())
            for key in ("hypothesis_ref", "strategy_ref", "strategy_version", "horizon")
        )
        and isinstance(value["scope"], dict)
        and set(value["scope"]) == {"instrument", "decision_scope"}
        and all(isinstance(item, str) and bool(item.strip()) for item in value["scope"].values())
    )


def _learning_inputs(snapshot: Mapping[str, object]) -> list[dict[str, Any]]:
    raw = snapshot.get("learning_inputs", [])
    if not isinstance(raw, list) or len(raw) > 100:
        raise ValueError("invalid frozen learning inputs")
    seen = set()
    for item in raw:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("result_ref"), str)
            or not item["result_ref"]
            or item["result_ref"] in seen
            or not _valid_binding(item.get("binding"))
            or item.get("verdict") not in {"REJECT", "PASS", "DEFER"}
            or not isinstance(item.get("governance"), dict)
            or item["governance"].get("activation_allowed") is not False
            or item["governance"].get("default_memory_changed") is not False
            or any(
                not isinstance(item.get(key), str) or not item[key].strip()
                for key in ("source_episode_key", "implementation_kind")
            )
            or any(
                not isinstance(item.get(key), str)
                or len(item[key]) != 64
                or any(char not in "0123456789abcdef" for char in item[key])
                for key in ("frozen_sha256", "experiment_sha256")
            )
            or not isinstance(item.get("source_refs"), list)
            or not item["source_refs"]
            or any(not isinstance(ref, str) or not ref.strip() for ref in item["source_refs"])
            or utc(datetime.fromisoformat(str(item["recorded_at"])))
            > utc(datetime.fromisoformat(str(snapshot["snapshot_at"])))
        ):
            raise ValueError("invalid learning provenance or PIT boundary")
        seen.add(item["result_ref"])
    return cast(list[dict[str, Any]], raw)


def _trade_review_inputs(snapshot: Mapping[str, object]) -> list[dict[str, Any]]:
    from futures_agent_os.learning_review.live_trade_reviews import validate_trade_review_inputs

    return validate_trade_review_inputs(snapshot)


def _validate_trade_review_consumption(output: Mapping[str, object], context: Mapping[str, object]) -> None:
    snapshot = cast(Mapping[str, object], context["snapshot"])
    reviews = _trade_review_inputs(snapshot)
    refs = cast(list[str], output["evidence_refs"]) + cast(list[str], output["counter_evidence_refs"])
    if any(review["review_ref"] not in refs for review in reviews):
        raise ValueError("Main failed to cite supplied closed trade review")


def _validate_learning_consumption(output: Mapping[str, object], context: Mapping[str, object]) -> None:
    snapshot = cast(Mapping[str, object], context.get("snapshot", {}))
    inputs = _learning_inputs(snapshot)
    if "learning_inputs" in context and context["learning_inputs"] != inputs:
        raise ValueError("learning inputs differ from frozen snapshot")
    target = output["research_binding"]
    if (output["decision"] == "CANDIDATE" or "strategy" in cast(list[str], output["roles"])) and target is None:
        raise ValueError("candidate requires an exact research target binding")
    if target is not None and not _valid_binding(target):
        raise ValueError("invalid research target binding")
    expected = snapshot.get("research_binding")
    if expected is not None and target != expected:
        raise ValueError("Main changed frozen research target")
    if "selected_research_binding" in context and target != context["selected_research_binding"]:
        raise ValueError("Main synthesis changed selected research target")
    consumption = output["learning_consumption"]
    if not isinstance(consumption, list) or len(consumption) != len(inputs):
        raise ValueError("Main did not consume every frozen result")
    by_ref = {item["result_ref"]: item for item in inputs}
    seen = set()
    for item in consumption:
        if (
            not isinstance(item, dict)
            or set(item) != {"result_ref", "disposition", "reason"}
            or not isinstance(item["result_ref"], str)
            or item["result_ref"] not in by_ref
            or item["result_ref"] in seen
            or item["disposition"] not in {"KEEP", "CHANGE", "OUT_OF_SCOPE"}
            or not isinstance(item["reason"], str)
            or not 1 <= len(item["reason"].strip()) <= 2000
        ):
            raise ValueError("invalid learning consumption")
        result = by_ref[item["result_ref"]]
        matches = target == result["binding"]
        if (item["disposition"] == "OUT_OF_SCOPE") == matches:
            raise ValueError("learning scope disposition contradicts exact binding")
        refs = cast(list[str], output["evidence_refs"]) + cast(list[str], output["counter_evidence_refs"])
        if item["result_ref"] not in refs:
            raise ValueError("Main failed to cite consumed result")
        if matches and result["verdict"] == "REJECT" and output["decision"] == "CANDIDATE":
            raise ValueError("rejected hypothesis repeated as supported candidate")
        seen.add(item["result_ref"])


def _provider_validation_failure(response: object, profile: ExpertProfile) -> str | None:
    if not isinstance(response, dict):
        return None
    from futures_agent_os.adapters.codex_app_server import receipt_non_availability

    for key, expected in (("model", profile.model), ("model_provider", "openai"), ("reasoning_effort", profile.effort)):
        value = response.get(key)
        if value is not None and value != expected:
            return "PROVIDER_PROFILE_MISMATCH"
    if response.get("reasoning_effort_error") == "EFFORT_METADATA_CONFLICT":
        return "PROVIDER_PROFILE_MISMATCH"
    for key in ("reroutes", "dynamic_calls", "server_requests"):
        value = response.get(key)
        if isinstance(value, list) and value:
            return "PROVIDER_POLICY_VIOLATION"
        if value is not None and not isinstance(value, list):
            return "PROVIDER_RECEIPT_INVALID"
    if receipt_non_availability(response):
        return "PROVIDER_REQUEST_REJECTED"
    return None


def _availability_receipt(response: object, profile: ExpertProfile) -> str | None:
    from futures_agent_os.adapters.codex_app_server import receipt_availability

    if (
        not isinstance(response, dict)
        or _provider_validation_failure(response, profile) is not None
        or response.get("reasoning_effort_error") is not None
        or response.get("model") != profile.model
        or response.get("model_provider") != "openai"
        or response.get("provider_response_observed") is not True
        or any(response.get(key) != [] for key in ("reroutes", "dynamic_calls", "server_requests"))
    ):
        return None
    return receipt_availability(response)


def _availability_trace_view(trace: Mapping[str, object], profile: ExpertProfile) -> dict[str, object]:
    """Use the same derived view for new and saved calls; never edit a checkpoint."""
    from futures_agent_os.adapters.codex_app_server import receipt_non_availability

    view = dict(trace)
    if view.get("status") == "COMPLETED":
        view.pop("availability_issue", None)
        return view
    receipt = view.get("provider_receipt")
    validation = view.get("validation_failure")
    has_validation = (
        isinstance(validation, Mapping) and isinstance(validation.get("code"), str) and bool(validation["code"])
    )
    explicit_code = _provider_validation_failure(receipt, profile)
    if explicit_code is not None and not has_validation:
        view["validation_failure"] = {"code": explicit_code, "boundary": "ExactProviderProfileAndToolPolicy"}
        has_validation = True
    # A definite parser/request failure is not a connection failure, even if an
    # old record also contains an inferred timer or stale availability marker.
    failure_code = view.get("failure_code")
    known_format = isinstance(failure_code, str) and failure_code in {
        "JSONDecodeError",
        "LocalWireSerializationError",
        "ParseError",
        "InvalidRequestError",
        "InvalidParamsError",
        "MethodNotFoundError",
    }
    provenance = receipt.get("timeout_provenance") if isinstance(receipt, Mapping) else None
    local_receipt = isinstance(provenance, Mapping) and provenance.get("origin") == "LOCAL_TRANSPORT_TIMER"
    completed_receipt = isinstance(receipt, Mapping) and receipt.get("status") == "completed" and not local_receipt
    if has_validation or known_format or receipt_non_availability(receipt) or completed_receipt:
        view.pop("availability_issue", None)
        return view
    issue = known_availability(view.get("availability_issue")) or _availability_receipt(receipt, profile)
    if issue is None and view.get("timeout_classification") == "LOCAL_TRANSPORT_TIMER":
        issue = AvailabilityIssue.LOCAL_TIMEOUT.value
    if issue is not None:
        view["availability_issue"] = issue
    else:
        view.pop("availability_issue", None)
    return view


class RequiredModelUnavailable(RuntimeError):
    """Required evidence was not evaluated due to an observed availability failure."""


class RequiredModelDeadlineUnavailable(TimeoutError):
    """Required evidence cannot be synthesized after a known local deadline."""


def invoke(
    profile: ExpertProfile,
    context: Mapping[str, object],
    transport: ModelTransport,
    *,
    profile_payload: dict[str, object] | None = None,
    timeout_seconds: int | None = None,
) -> dict[str, object]:
    """One exact provider turn. Qualification uses the identical versioned call."""
    identity = profile_payload or profile.payload()
    timeout = min(profile.timeout_seconds, timeout_seconds or profile.timeout_seconds)
    if timeout < 1:
        raise TimeoutError("no provider deadline remains")
    started = datetime.now(UTC)
    trace: dict[str, object] = {
        "profile": identity,
        "profile_sha256": digest(identity),
        "input": dict(context),
        "input_sha256": digest(context),
        "started_at": started.isoformat(),
        "deadline": (started + timedelta(seconds=timeout)).isoformat(),
        "budget": {"tokens": profile.max_tokens, "wall_seconds": timeout, "tools": 0},
        "implementation_kind": "LLM_PROVIDER",
        "tool_calls": [],
    }
    try:
        response = dict(
            transport(
                {
                    "model": profile.model,
                    "effort": profile.effort,
                    "instructions": prompt(profile.role, profile.revision),
                    "developer_instructions": prompt(profile.role, profile.revision),
                    "input": canonical(context),
                    "tools": (),
                    "expected_provider_environment": identity["provider_environment"],
                    "model_budget_policy": identity["model_budget_policy"],
                    "output_schema": schema(profile.role),
                    "timeout_seconds": timeout,
                    "runner_binary": profile.runner_binary,
                }
            )
        )
        trace["provider_receipt"] = response
        timeout_provenance = response.get("timeout_provenance")
        if isinstance(timeout_provenance, dict) and timeout_provenance.get("origin") == "LOCAL_TRANSPORT_TIMER":
            from futures_agent_os.adapters.codex_app_server import LocalProviderDeadlineExceeded

            deadline_error = LocalProviderDeadlineExceeded(
                str(timeout_provenance.get("wait_stage", "UNKNOWN")),
                str(timeout_provenance.get("original_error_type", "UNKNOWN")),
            )
            issue = _availability_receipt(response, profile)
            if issue is not None:
                setattr(deadline_error, "availability_issue", issue)
            raise deadline_error
        if (
            response.get("status") != "completed"
            or response.get("timed_out") is not False
            or response.get("model") != profile.model
            or response.get("reasoning_effort") != profile.effort
            or response.get("model_provider") != "openai"
            or response.get("provider_response_observed") is not True
            or any(response.get(key) != [] for key in ("reroutes", "dynamic_calls", "server_requests"))
        ):
            raise ValueError("exact provider or empty tool policy failed")
        kinds = response.get("item_types")
        if (
            not isinstance(kinds, list)
            or "agentMessage" not in kinds
            or not set(kinds) <= {"agentMessage", "reasoning", "userMessage"}
        ):
            raise ValueError("invalid provider item types")
        usage = response.get("usage")
        if (
            not isinstance(usage, dict)
            or any(
                type(usage.get(k)) is not int or usage[k] < 0 for k in ("inputTokens", "outputTokens", "totalTokens")
            )
            or usage["inputTokens"] + usage["outputTokens"] != usage["totalTokens"]
            or profile.max_tokens is not None
            and usage["totalTokens"] > profile.max_tokens
        ):
            valid_counts = (
                isinstance(usage, dict)
                and all(
                    type(usage.get(k)) is int and usage[k] >= 0 for k in ("inputTokens", "outputTokens", "totalTokens")
                )
                and usage["inputTokens"] + usage["outputTokens"] == usage["totalTokens"]
            )
            trace["token_usage_validation"] = {
                "code": "OBSERVED_TOTAL_EXCEEDS_LOCAL_CAP" if valid_counts else "MALFORMED_OR_INCONSISTENT_USAGE",
                "local_total_token_cap": profile.max_tokens,
                "observed_total_tokens": cast(dict[str, object], usage)["totalTokens"] if valid_counts else None,
            }
            raise ValueError("invalid token receipt or budget exceeded")
        for key, ceiling in (
            ("cachedInputTokens", "inputTokens"),
            ("cacheWriteInputTokens", "inputTokens"),
            ("reasoningOutputTokens", "outputTokens"),
        ):
            if key in usage and (type(usage[key]) is not int or not 0 <= usage[key] <= usage[ceiling]):
                raise ValueError("invalid optional token usage")
        trace["token_budget_warnings"] = token_budget_warnings(
            profile.role,
            usage,
            context,
            max_tokens=None if profile.max_tokens is None else max(TOTAL_TOKEN_CAP, profile.max_tokens),
        )
        finals = response.get("final_texts")
        if not isinstance(finals, list) or len(finals) != 1:
            raise ValueError("nonunique final message")
        trace["output"] = _validate_output(
            json.loads(finals[0]), set(cast(list[str], context["allowed_refs"])), profile.role
        )
        if profile.role == "strategy":
            item = cast(dict[str, object], trace["output"])
            target = item["research_binding"]
            selected = context.get("selected_research_binding")
            if target is not None and (not _valid_binding(target) or target != selected):
                raise ValueError("strategy target differs from selected exact binding")
            if item["decision"] == "CANDIDATE" and (target is None or selected is None):
                raise ValueError("strategy candidate lacks selected exact binding")
        if profile.role in MAIN_ROLES:
            _validate_learning_consumption(cast(dict[str, object], trace["output"]), context)
            _validate_trade_review_consumption(cast(dict[str, object], trace["output"]), context)
        if (datetime.now(UTC) - started).total_seconds() > timeout:
            raise TimeoutError("provider exceeded deadline")
        trace["status"] = "COMPLETED"
    except Exception as error:
        from futures_agent_os.adapters.codex_app_server import exception_availability

        receipt = trace.get("provider_receipt")
        validation_code = _provider_validation_failure(receipt, profile)
        if validation_code is not None:
            trace["validation_failure"] = {"code": validation_code, "boundary": "ExactProviderProfileAndToolPolicy"}
            issue = None
        else:
            issue = exception_availability(error)
            if issue is None and isinstance(receipt, dict):
                issue = _availability_receipt(receipt, profile)
        if issue is not None:
            trace["availability_issue"] = issue
        if (
            profile.role == "strategy"
            and "strategy_intent_contract" in context
            and isinstance(error, ValueError)
            and str(error) == "protection max loss must be a finite positive amount"
        ):
            trace["validation_failure"] = {
                "code": "STRATEGY_MAX_LOSS_INVALID",
                "field": "strategy_intent.max_loss",
                "boundary": "ProtectionIntent",
                "reason": "Expected a finite strictly positive decimal amount; original provider receipt retained",
            }
        local_timer = getattr(error, "timeout_origin", None) == "LOCAL_TRANSPORT_TIMER"
        elapsed_deadline = (datetime.now(UTC) - started).total_seconds() >= timeout
        trace.update(
            status="DEFERRED",
            failure_code=type(error).__name__,
            deadline_exceeded=local_timer or elapsed_deadline,
            timeout_classification="LOCAL_TRANSPORT_TIMER"
            if local_timer
            else "ELAPSED_DEADLINE_INFERENCE"
            if elapsed_deadline
            else "PROVIDER_ERROR",
        )
        if local_timer:
            trace["timeout_provenance"] = {
                "origin": "LOCAL_TRANSPORT_TIMER",
                "wait_stage": getattr(error, "wait_stage", "UNKNOWN"),
                "original_error_type": getattr(error, "original_error_type", "UNKNOWN"),
            }
    trace = _availability_trace_view(trace, profile)
    trace["finished_at"] = datetime.now(UTC).isoformat()
    return trace


class ExpertRegistry:
    """Operator-owned checkpoint file; never changes global model config.

    Activation is explicitly separate from successful qualification. Each receipt
    binds the exact executable, role, prompt, schema and empty toolset.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def declared_specialist_cap(self, role: str) -> int:
        """Planning bound only; never qualification or permission to dispatch."""
        if role not in KINDS:
            raise ValueError("SPECIALIST_CAP_ROLE_REQUIRED")
        root = json.loads(self.path.read_text())
        profile = ExpertProfile(**root["profiles"][role]["config"])
        profile._validate_config()
        if profile.role != role:
            raise ValueError("role profile mismatch")
        return max(TOTAL_TOKEN_CAP, cast(int, profile.max_tokens))

    def resolve(
        self, role: str, snapshot: Mapping[str, object], now: datetime
    ) -> tuple[ExpertProfile, dict[str, object]]:
        root = json.loads(self.path.read_text())
        activation = root["activation"]
        if (
            activation["mode"] != "SHADOW"
            or activation["account_id"] != snapshot["account_id"]
            or activation["decision_scope"] != snapshot["decision_scope"]
            or not activation_is_current(activation, now)
        ):
            raise ValueError("expert activation is not applicable")
        entry = root["profiles"][role]
        profile = ExpertProfile(**entry["config"])
        if profile.role != role:
            raise ValueError("role profile mismatch")
        payload = profile.payload()
        receipt = entry["qualification"]
        if (
            receipt["status"] != "COMPLETED"
            or receipt["profile_sha256"] != digest(payload)
            or activation["profiles_sha256"]
            != digest({key: value["qualification"]["profile_sha256"] for key, value in root["profiles"].items()})
        ):
            raise RuntimeBindingError("EXPERT_QUALIFICATION_CHANGED")
        # Revalidate stored exact provider/output/usage, rather than accepting a status label.
        replay = invoke(profile, receipt["input"], lambda request: receipt["provider_receipt"], profile_payload=payload)
        if replay["status"] != "COMPLETED":
            raise ValueError("invalid expert qualification provider receipt")
        return profile, {"activation": activation, "qualification": receipt, "profile": payload}


class TraceJournal(Protocol):
    def get(self, key: str, request_hash: str) -> dict[str, object] | None: ...
    def put(self, key: str, request_hash: str, trace: dict[str, object]) -> dict[str, object]: ...


class PostgresExpertJournal:
    def __init__(self, engine: Engine, command: StageCommand, deadline: datetime) -> None:
        self.engine, self.command, self.deadline = engine, command, deadline

    def get(self, key: str, request_hash: str) -> dict[str, object] | None:
        with self.engine.connect() as con:
            row = (
                con.execute(
                    text(
                        "SELECT request_sha256,content,content_sha256 FROM agent_shadow.expert_trace WHERE run_id=:run AND task_key=:key"
                    ),
                    {"run": self.command.run_id, "key": key},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        if row["request_sha256"] != request_hash or digest(row["content"]) != row["content_sha256"]:
            raise ValueError("expert checkpoint input changed")
        return dict(row["content"])

    def put(self, key: str, request_hash: str, trace: dict[str, object]) -> dict[str, object]:
        with self.engine.begin() as con:
            row = (
                con.execute(
                    text("""SELECT lease_owner,fencing_token,lease_expires_at,clock_timestamp() AS now
                FROM agent_checkpoint.v3_autonomy_workflow_run WHERE run_id=:run FOR UPDATE"""),
                    {"run": self.command.run_id},
                )
                .mappings()
                .one()
            )
            if (
                row["lease_owner"] != self.command.lease_owner
                or row["fencing_token"] != self.command.fencing_token
                or row["lease_expires_at"] is None
                or row["lease_expires_at"] <= row["now"]
                or row["now"] >= self.deadline
            ):
                raise RuntimeError("stale or expired expert trace writer")
            con.execute(
                text("""INSERT INTO agent_shadow.expert_trace(run_id,task_key,request_sha256,content,content_sha256)
                VALUES (:run,:key,:request,CAST(:content AS jsonb),:sha) ON CONFLICT DO NOTHING"""),
                {
                    "run": self.command.run_id,
                    "key": key,
                    "request": request_hash,
                    "content": canonical(trace),
                    "sha": digest(trace),
                },
            )
        result = self.get(key, request_hash)
        assert result is not None
        return result


def _ref(kind: ArtifactKind, content: object, as_of: RecordedAt) -> ArtifactRef:
    sha = digest(content)
    return ArtifactRef(
        EntityId.deterministic("artifact", kind.value + sha), kind, SchemaVersion(1, 0), "sha256:" + sha, as_of, as_of
    )


def ref_id(ref: ArtifactRef) -> str:
    return str(ref.artifact_id)


LEGACY_REVIEW_BUDGET = "LEGACY_120"
RESERVED_REVIEW_BUDGET = "BOUNDED_170_WITH_SYNTHESIS_RESERVE"


@dataclass(frozen=True)
class ReviewBudget:
    wall_seconds: int = 120
    dispatch_seconds: int = 115
    specialist_seconds: int = 65
    synthesis_reserve_seconds: int = 0


class ExpertShadowCoordinator:
    """Bounded research graph; enclosing workflow leases remain authoritative."""

    def __init__(
        self,
        registry: ExpertRegistry,
        transport: ModelTransport,
        engine: Engine,
        execution_policy: Mapping[str, object],
    ) -> None:
        self.registry, self.transport, self.engine = registry, transport, engine
        # This is an explicit governed policy reference, never a model fallback.
        self.execution_policy = json.loads(canonical(execution_policy))
        budget_mode = self.execution_policy.get("review_budget_mode", LEGACY_REVIEW_BUDGET)
        if budget_mode not in (LEGACY_REVIEW_BUDGET, RESERVED_REVIEW_BUDGET):
            raise ValueError("INVALID_REVIEW_BUDGET_MODE")
        self.review_budget = ReviewBudget(170, 165, 90, 45) if budget_mode == RESERVED_REVIEW_BUDGET else ReviewBudget()
        from .strategy_data_requirements import StrategyDataRegistry

        self.strategy_data_registry = StrategyDataRegistry.from_policy(self.execution_policy)

    def validate_result(self, result: Mapping[str, object], snapshot: Mapping[str, object], now: datetime) -> bool:
        try:
            if result.get("strategy_data_policy_sha256") not in (None, digest(self.execution_policy)):
                return False
            for role, binding in cast(dict[str, dict[str, object]], result["bindings"]).items():
                _, current = self.registry.resolve(role, snapshot, now)
                if digest(current) != digest(binding):
                    return False
            return True
        except KeyError, ValueError, OSError, subprocess.SubprocessError:
            return False

    def _blocked_recovery_event(
        self, command: StageCommand, snapshot: Mapping[str, object], now: datetime
    ) -> dict[str, object] | None:
        # ShadowOwner has already checked exact durable event budget and current
        # source freshness. This gate grants no authority and creates no event.
        if (
            getattr(command, "trigger_origin", None) is not TriggerOrigin.SYSTEM
            or getattr(command, "stage", None) is not WorkflowStage.OPPORTUNITY_SCAN
            or snapshot.get("event_origin") != "SYSTEM"
            or snapshot.get("decision_scope") != "main-lh-i-simulation"
            or snapshot.get("instrument")
            not in {"DCE.LH2701", "DCE.I2701", *self.execution_policy.get("direct_strategy_instruments", ())}
            or self.execution_policy.get("scope")
            not in {"LH2701_I2701_LOCAL_SIMULATION_ONLY", "TEN_CONTRACT_LOCAL_SIMULATION_ONLY"}
            or type(self.execution_policy.get("version")) is not int
            or self.execution_policy.get("version") != 1
            or self.execution_policy.get("registered") is not True
            or self.execution_policy.get("execution_authority") is not False
        ):
            return None
        instrument = cast(str, snapshot["instrument"])
        exchange, contract_name = instrument.split(".", 1)
        variety = "".join(ch for ch in contract_name if ch.isalpha())
        system_symbol = "KQ.m@" + exchange + "." + (variety if exchange == "CZCE" else variety.lower())
        facts = snapshot.get("event_facts")
        if not isinstance(facts, dict) or set(facts) != {
            "outage_id",
            "reason",
            "symbol",
            "started_at",
            "ended_at",
            "recovered_snapshot_id",
        }:
            return None
        try:
            if (
                type(facts["outage_id"]) is not int
                or facts["outage_id"] < 1
                or facts["reason"] != "SERVICE_RESTART_GAP"
                or facts["symbol"] not in (None, snapshot["instrument"], system_symbol)
                or snapshot.get("source_event_ref") != f"simulation-outage:{facts['outage_id']}:ended"
                or snapshot.get("source_event_sha256") != digest(facts)
                or snapshot.get("source_event_at") != facts["ended_at"]
                or snapshot.get("scheduled_for") != facts["ended_at"]
            ):
                return None
            started, ended, captured = (
                datetime.fromisoformat(cast(str, value))
                for value in (facts["started_at"], facts["ended_at"], snapshot["snapshot_at"])
            )
            if (
                any(value.utcoffset() is None for value in (started, ended, captured))
                or not started <= ended <= captured <= now
            ):
                return None
            recovered = UUID(facts["recovered_snapshot_id"])
            if str(recovered) != facts["recovered_snapshot_id"] or recovered.version != 7:
                return None
            from .strategy_data_requirements import VERSION as DATA_VERSION

            if DATA_VERSION != "arch008-strategy-data/1":
                return None
            contracts = tuple(
                contract
                for contract in self.strategy_data_registry.contracts
                if contract.instrument == snapshot["instrument"]
                and contract.decision_scope == snapshot["decision_scope"]
            )
            if not contracts:
                return None
            assessments = [self.strategy_data_registry.assess(contract.binding, snapshot) for contract in contracts]
            if not all(
                item.get("version") == DATA_VERSION
                and item.get("status") == "BLOCKED"
                and item.get("binding") == contract.binding
                and item.get("contract_sha256") == digest(asdict(contract))
                and isinstance(item.get("gaps"), list)
                and item["gaps"]
                and all(isinstance(gap, str) and gap for gap in item["gaps"])
                for contract, item in zip(contracts, assessments, strict=True)
            ):
                return None
        except Exception:
            # Ambiguous evidence/assessment retains the existing graph path.
            return None
        return {
            "contract_version": VERSION,
            "decision": "DEFER",
            "candidate_ready": False,
            "summary": "行情恢复后，策略所需资料尚不齐全，本轮暂缓",
            "failure_code": "RECOVERY_STRATEGY_DATA_BLOCKED",
            "snapshot_sha256": digest(snapshot),
            "execution_authority": False,
            "side_effects": [],
            "bindings": {},
            "traces": {},
            "implementation_kind": "DETERMINISTIC_RECOVERY_DATA_GATE",
            "provider_dispatch": {"status": "NOT_INVOKED", "reason": "ALL_APPLICABLE_STRATEGY_DATA_BLOCKED"},
            "strategy_data_policy_sha256": digest(self.execution_policy),
            "strategy_data_assessments": assessments,
            "strategy_data_assessment": assessments[0],
            "data_gaps": sorted({gap for item in assessments for gap in item["gaps"]}),
        }

    def __call__(self, command: StageCommand, snapshot: Mapping[str, object], now: datetime) -> dict[str, object]:
        blocked = self._blocked_recovery_event(command, snapshot, now)
        if blocked is not None:
            from . import bar_review

            if bar_review.configured(snapshot, self.execution_policy):
                binding = bar_review.binding(snapshot, self.execution_policy)
                assessment = self.strategy_data_registry.assess(binding, snapshot)
                blocked["deterministic_entry"] = bar_review.evaluate(snapshot, self.execution_policy, assessment)
                blocked["summary"] = bar_review.chinese_summary(
                    snapshot, cast(dict[str, Any], blocked["deterministic_entry"]), blocked
                )
            return blocked
        journal = PostgresExpertJournal(self.engine, command, self._review_deadline(snapshot, now))
        return self.run(snapshot, now, journal, str(command.run_id))

    def _review_deadline(self, snapshot: Mapping[str, object], now: datetime) -> datetime:
        deadline = now + timedelta(seconds=self.review_budget.wall_seconds)
        if self.review_budget.synthesis_reserve_seconds:
            deadline = min(deadline, utc(datetime.fromisoformat(str(snapshot["snapshot_at"]))) + timedelta(minutes=5))
            if "phase_end" in snapshot:
                deadline = min(deadline, utc(datetime.fromisoformat(str(snapshot["phase_end"]))))
        return deadline

    def review(self, command: StageCommand, snapshot: Mapping[str, object], now: datetime) -> dict[str, object]:
        """Use the installed Main on archived sources without an execution stage."""
        cutoff = RecordedAt(datetime.fromisoformat(str(snapshot["snapshot_at"])))
        source = _ref(ArtifactKind.MARKET_SNAPSHOT, snapshot, cutoff)
        reviews = _trade_review_inputs(snapshot)
        refs = [str(item["review_ref"]) for item in reviews]
        result: dict[str, object] = {
            "contract_version": VERSION,
            "snapshot_sha256": digest(snapshot),
            "review_only": True,
            "decision": "DEFER",
            "summary": "No committed closed-trade evidence is available",
            "candidate_ready": False,
            "bindings": {},
            "traces": {},
            "execution_authority": False,
        }
        if not reviews:
            return result
        role = "main_synthesize"
        profile, binding = self.registry.resolve(role, snapshot, now)
        inputs = {
            "snapshot": dict(snapshot),
            "source_ref": ref_id(source),
            "allowed_refs": [ref_id(source), *refs],
            "parent_run_id": str(command.run_id),
            "as_of": cutoff.value.isoformat(),
            "expires_at": (cutoff.value + timedelta(minutes=5)).isoformat(),
            "learning_inputs": [],
            "selected_research_binding": None,
            "expert_artifacts": {},
            "blocking": True,
            "review_task": "Review only these committed historical closed trades. Explain what they show, what remains unknown and the next research work. Current trading session and fresh quotes are intentionally absent. Return NO_TRADE or DEFER; no roles, no candidate or executable intent.",
        }
        journal = PostgresExpertJournal(self.engine, command, now + timedelta(seconds=180))
        request = digest({"input": inputs, "profile": binding["profile"]})
        trace = journal.get("post_trade_main", request)
        if trace is None:
            trace = invoke(profile, inputs, self.transport, profile_payload=cast(dict[str, object], binding["profile"]))
            trace["binding"] = binding
            trace = journal.put("post_trade_main", request, trace)
        result.update(
            bindings={role: binding},
            traces={role: trace},
            trace_refs=[f"expert-trace:{command.run_id}:post_trade_main"],
        )
        if trace.get("status") == "COMPLETED":
            output = cast(dict[str, object], trace["output"])
            result.update(
                decision=output["decision"] if output["decision"] in {"NO_TRADE", "DEFER"} else "DEFER",
                summary=output["summary"],
                trade_review_consumption={role: {"review_refs": refs, "judgment_explanation": output["summary"]}},
                research_result=output,
            )
        else:
            result.update(
                summary="Main post-trade review provider did not complete", failure_code=trace.get("failure_code")
            )
        return result

    def run(
        self, snapshot: Mapping[str, object], now: datetime, journal: TraceJournal, run_id: str
    ) -> dict[str, object]:
        started = monotonic()
        timing = StageTiming(monotonic, started)
        budget = self.review_budget
        review_deadline = self._review_deadline(snapshot, now)
        effective_wall_seconds = min(budget.wall_seconds, max(0.0, (review_deadline - now).total_seconds()))
        graph_deadline = started + effective_wall_seconds
        dispatch_deadline = graph_deadline - (budget.wall_seconds - budget.dispatch_seconds)
        presynthesis_deadline = dispatch_deadline - budget.synthesis_reserve_seconds
        cutoff = RecordedAt(datetime.fromisoformat(str(snapshot["snapshot_at"])))
        expiry = RecordedAt(cutoff.value + timedelta(minutes=5))
        source_ref = _ref(ArtifactKind.MARKET_SNAPSHOT, snapshot, cutoff)
        from futures_agent_os.agent_orchestration.research_model_view import (
            research_model_view,
            compact_model_fan_in,
            simulation_model_summary,
            uses_direct_strategy,
        )

        from . import bar_review

        bar_mode = bar_review.enabled(self.execution_policy)
        entry_kind = bar_review.KIND if bar_mode else bar_review.LEGACY_KIND
        with timing.span("compaction", "graph"):
            direct_strategy = uses_direct_strategy(snapshot, self.execution_policy)
            model_view = simulation_model_summary if direct_strategy else research_model_view
            base: dict[str, object] = {
                "snapshot": (
                    simulation_model_summary(snapshot, full_snapshot_ref=ref_id(source_ref), bar_review=True)
                    if bar_mode
                    else model_view(snapshot, full_snapshot_ref=ref_id(source_ref))
                ),
                "source_ref": ref_id(source_ref),
                "allowed_refs": [ref_id(source_ref)],
                "parent_run_id": run_id,
                "as_of": cutoff.value.isoformat(),
                "expires_at": expiry.value.isoformat(),
            }
        learning_inputs = _learning_inputs(snapshot)
        learning_refs = [str(item["result_ref"]) for item in learning_inputs]
        trade_review_inputs = _trade_review_inputs(snapshot)
        trade_review_refs = [str(item["review_ref"]) for item in trade_review_inputs]
        base["learning_inputs"] = learning_inputs
        traces: dict[str, dict[str, object]] = {}
        bindings: dict[str, dict[str, object]] = {}
        lock = Lock()
        binding_failures: list[dict[str, str]] = []
        specialist_token_cap = SPECIALIST_AGGREGATE_TOKEN_CAP
        specialist_caps: dict[str, int] = {}
        deterministic_entry = None
        deterministic_strategy = None

        def call(
            role: str, inputs: Mapping[str, object], token=None, scope_deadline: float | None = None
        ) -> dict[str, object]:
            if role == "strategy" and deterministic_strategy is not None:
                request_hash = digest({"deterministic_entry": deterministic_entry, "input": inputs})
                saved = journal.get(role, request_hash)
                trace = saved or journal.put(
                    role,
                    request_hash,
                    {
                        "status": "COMPLETED",
                        "output": deterministic_strategy,
                        "implementation_kind": entry_kind,
                        "execution_authority": False,
                    },
                )
                with lock:
                    traces[role] = {**trace, "checkpoint_reused": saved is not None}
                return trace
            if monotonic() >= dispatch_deadline:
                raise TimeoutError("graph deadline exhausted")
            try:
                with timing.span("role_resolve", role):
                    profile, binding = self.registry.resolve(role, snapshot, datetime.now(UTC))
            except RuntimeBindingError as error:
                with lock:
                    binding_failures.append({"code": error.code, "role": role})
                raise
            # Planning never authorizes a larger fresh provider budget. A config
            # increase after discovery must wait for a new graph/task budget.
            if role in specialist_caps and (profile.max_tokens is None or profile.max_tokens > specialist_caps[role]):
                raise ValueError("SPECIALIST_CAP_CHANGED_BEFORE_DISPATCH")
            if (
                role == "main_select"
                and profile.revision >= 6
                and "strategy_data_contracts" not in self.execution_policy
            ):
                raise ValueError("VERSIONED_STRATEGY_DATA_POLICY_REQUIRED")
            if "strategy_data_contracts" in self.execution_policy and role in DATA_ROLES and profile.revision < 6:
                raise ValueError("STRATEGY_DATA_PROFILE_REVISION_6_REQUIRED")
            if role == "strategy":
                inputs = strategy_intent_contract_input(inputs, snapshot, self.execution_policy)
            with timing.span("request_prepare", role):
                request_hash = digest({"input": inputs, "profile": binding["profile"]})
            with timing.span("journal_get", role):
                saved = journal.get(role, request_hash)
            remaining = dispatch_deadline - monotonic()
            if budget.synthesis_reserve_seconds and role != "main_synthesize":
                remaining = min(remaining, presynthesis_deadline - monotonic())
            if scope_deadline is not None:
                remaining = min(remaining, scope_deadline - monotonic())
            if remaining < 1:
                raise TimeoutError("graph provider deadline exhausted")

            def timed_transport(request):
                with timing.span("provider_transport", role):
                    return self.transport(request)

            with timing.span("invoke", role):
                trace = saved or invoke(
                    profile,
                    inputs,
                    timed_transport,
                    profile_payload=cast(dict[str, object], binding["profile"]),
                    timeout_seconds=_turn_timeout(profile.timeout_seconds, remaining),
                )
            if saved is None:
                if token is not None:
                    token.raise_if_cancelled()
                trace["binding"] = binding
                with timing.span("journal_put", role):
                    trace = journal.put(role, request_hash, trace)
            if saved is not None:
                trace = _availability_trace_view(trace, profile)
            with lock:
                traces[role], bindings[role] = {**trace, "checkpoint_reused": saved is not None}, binding
            return trace

        def output(trace: Mapping[str, object]) -> dict[str, object]:
            if trace["status"] != "COMPLETED":
                raise ValueError("required model turn unavailable")
            return cast(dict[str, object], trace["output"])

        result: dict[str, object] = {
            "contract_version": VERSION,
            "decision": "DEFER",
            "summary": "Required specialist evidence unavailable",
            "snapshot_sha256": digest(snapshot),
            "execution_authority": False,
            "side_effects": [],
            "catalog_version": "1.6",
            "started_at": now.isoformat(),
        }
        selection = cast(dict[str, object], snapshot.get("learning_input_selection", {}))
        learning_truncated = int(str(selection.get("omitted_count", 0))) > 0
        result["learning_input_selection"] = selection
        result["learning_limitations"] = (
            ["Learning history was truncated; omitted results may reject this candidate"] if learning_truncated else []
        )
        scoped_data = False
        required_roles = set(REQUIRED)
        try:
            scoped_data = "strategy_data_contracts" in self.execution_policy
            if scoped_data:
                base["strategy_data_registry"] = [
                    {"binding": item.binding, "assessment": self.strategy_data_registry.assess(item.binding, snapshot)}
                    for item in self.strategy_data_registry.contracts
                    if item.instrument == snapshot.get("instrument")
                    and item.decision_scope == snapshot.get("decision_scope")
                ]
                result["strategy_data_policy_sha256"] = digest(self.execution_policy)
                result["strategy_data_assessments"] = [
                    entry["assessment"] for entry in cast(list[dict[str, Any]], base["strategy_data_registry"])
                ]
            scanner = bar_review.configured(snapshot, self.execution_policy)
            automatic_selection = scanner or direct_strategy
            if scanner:
                scanner_binding = bar_review.binding(snapshot, self.execution_policy)
                scanner_assessment = self.strategy_data_registry.assess(scanner_binding, snapshot)
                deterministic_entry = bar_review.evaluate(snapshot, self.execution_policy, scanner_assessment)
                result["deterministic_entry"] = deterministic_entry
                signal = deterministic_entry["candidate"]
                if bar_mode and signal:
                    base["proposal_review"] = bar_review.projection(signal)
                # A held strategy or missing evidence is not a market verdict.
                empty_decision = "NO_TRADE"
                if bar_mode and deterministic_entry.get("input_failure") not in (None, "ENTRY_SPREAD_OUT_OF_RANGE"):
                    empty_decision = "DEFER"
                selected = {
                    "decision": "CANDIDATE" if signal else empty_decision,
                    "roles": ["strategy"] if signal else [],
                    "summary": bar_review.chinese_summary(snapshot, deterministic_entry),
                    "research_binding": scanner_binding,
                    "learning_consumption": [],
                    "evidence_refs": [ref_id(source_ref)],
                }
                result["selection_dispatch"] = {"status": "NOT_INVOKED", "reason": entry_kind}
                deterministic_strategy = {
                    **selected,
                    "roles": [],
                    "counter_evidence_refs": [],
                    "unknowns": [],
                    "warnings": ["Unvalidated deterministic proposal; no return or execution claim"],
                    "confidence": "0",
                    "severity": "NONE",
                    "claims": [],
                    "deterministic_entry": base.get("proposal_review") if bar_mode else deterministic_entry,
                    "strategy_intent": {
                        "thesis": bar_review.thesis(signal["strategy"])
                        if bar_mode and signal
                        else (
                            "Current quote trigger: LONG bid >= latest available completed 1m high + 1 tick; "
                            "SHORT ask <= latest available completed 1m low - 1 tick. "
                            "No 1m close confirmation is required. Target: high for LONG or low for SHORT "
                            "of the observed completed 5m range in this continuous phase."
                        ),
                        "invalidation": "Absolute structure stop or entry expiry",
                        "target_risk": signal["estimated_stressed_stop_loss_cny"] if signal else "0",
                        "exit_intent": "Target or stop; exit_deadline ten minutes from signal capped by phase end",
                        "stop_condition": signal["stop"] if signal else "Unavailable",
                        "max_loss": signal["estimated_stressed_stop_loss_cny"] if signal else "0",
                    },
                }
            elif automatic_selection:
                entries = cast(list[dict[str, Any]], base["strategy_data_registry"])
                if len(entries) != 1:
                    raise ValueError("DIRECT_STRATEGY_REQUIRES_ONE_EXACT_DATA_CONTRACT")
                entry = entries[0]
                eligible = entry["assessment"]["status"] == "DATA_SUFFICIENT" and not entry["assessment"]["gaps"]
                selected = {
                    "decision": "CANDIDATE" if eligible else "DEFER",
                    "roles": ["strategy"] if eligible else [],
                    "summary": "资料合格，已派发策略评估多空" if eligible else "策略资料不足，本轮未进入策略评估",
                    "research_binding": entry["binding"],
                    "evidence_refs": [ref_id(source_ref)],
                }
                result["selection_dispatch"] = {"status": "NOT_INVOKED", "reason": "DIRECT_STRATEGY_EVALUATION"}
            else:
                selected = output(
                    call(
                        "main_select",
                        {**base, "allowed_refs": [ref_id(source_ref)] + learning_refs + trade_review_refs},
                    )
                )
            result["learning_consumption"] = (
                {} if automatic_selection else {"main_select": selected["learning_consumption"]}
            )
            if trade_review_inputs and not automatic_selection:
                result["trade_review_consumption"] = {
                    "main_select": {"review_refs": trade_review_refs, "judgment_explanation": selected["summary"]}
                }
            result["research_binding"] = selected["research_binding"]
            result["learning_contract_version"] = LEARNING_VERSION
            base["selected_research_binding"] = selected["research_binding"]
            roles = list(cast(list[str], selected["roles"]))
            candidate = selected["decision"] == "CANDIDATE" or "strategy" in roles
            from futures_agent_os.agent_orchestration.research_proposals import candidate_research_gaps

            selected_contract = (
                self.strategy_data_registry.resolve(selected["research_binding"]) if scoped_data else None
            )
            proposal_gaps = (
                candidate_research_gaps(snapshot, selected["research_binding"], data_contract=selected_contract)
                if candidate
                else []
            )
            result["research_proposal_gaps"] = proposal_gaps
            assessment: dict[str, Any] = {}
            if scoped_data:
                assessment = self.strategy_data_registry.assess(selected["research_binding"], snapshot)
                result["strategy_data_assessment"] = assessment
                base["strategy_data_assessment"] = assessment
                required_roles = set(assessment["required_roles"])
            if candidate:
                roles = list(set(roles) | required_roles) if scoped_data else list(REQUIRED)
                if self.execution_policy.get("mode") == "ADVISOR_REQUIRED":
                    roles.append("execution_advisor")
            if not roles:
                result.update(
                    decision=selected["decision"],
                    summary=selected["summary"],
                    candidate_ready=False,
                    evidence_refs=selected["evidence_refs"],
                )
            else:
                if not scoped_data and "research" in roles and "market_regime" not in roles:
                    roles.append("market_regime")
                roles = [role for role in KINDS if role in roles]
                artifacts: dict[str, tuple[ArtifactRef, dict[str, object]]] = {}
                structured_artifacts: dict[str, object] = {}

                def dependencies(role: str) -> tuple[str, ...]:
                    upstream = {
                        "research": ("market_regime",),
                        "strategy": ("market_regime", "research"),
                        "pre_trade_critic": ("strategy",),
                        "portfolio": ("strategy", "pre_trade_critic"),
                        "risk_analyst": ("market_regime", "strategy", "portfolio"),
                        "execution_advisor": ("strategy", "risk_analyst"),
                    }
                    if scoped_data:
                        if role == "research" and (not candidate or "research" not in required_roles):
                            return ()
                        return tuple(dep for dep in upstream.get(role, ()) if dep in roles and dep in required_roles)
                    return tuple(dep for dep in upstream.get(role, ()) if dep in roles)

                for role in roles:
                    if role == "strategy" and deterministic_strategy is not None:
                        specialist_caps[role] = TOTAL_TOKEN_CAP
                        continue
                    specialist_caps[role] = TOTAL_TOKEN_CAP
                    try:
                        with timing.span("cap_discovery", role):
                            declared_cap = getattr(self.registry, "declared_specialist_cap", None)
                            if callable(declared_cap):
                                cap = declared_cap(role)
                                if type(cap) is not int or not TOTAL_TOKEN_CAP <= cap <= CURRENT_TOTAL_TOKEN_CAP:
                                    raise ValueError("INVALID_SPECIALIST_PLANNING_CAP")
                            else:
                                # Preserve duck-typed test/alternate registry contracts.
                                qualified_profile, _ = self.registry.resolve(role, snapshot, datetime.now(UTC))
                                cap = max(TOTAL_TOKEN_CAP, cast(int, qualified_profile.max_tokens))
                    except Exception:
                        # Discovery preserves normal worker/fan-in failure semantics.
                        pass
                    else:
                        specialist_caps[role] = cap
                specialist_token_cap += sum(cap - TOTAL_TOKEN_CAP for cap in specialist_caps.values())
                specialist_deadline = min(presynthesis_deadline, monotonic() + budget.specialist_seconds)
                specialist_millis = budget.specialist_seconds * 1000
                if budget.synthesis_reserve_seconds:
                    specialist_millis = min(specialist_millis, max(1, int((specialist_deadline - monotonic()) * 1000)))
                with timing.span("fanin_prepare", "graph"):
                    tasks = tuple(
                        CollaborationTask(
                            role,
                            AgentRoleId(role),
                            (source_ref,),
                            KINDS[role],
                            (),
                            dependencies(role),
                            SpecialistTaskLimit(specialist_caps[role], 0, specialist_millis, 1),
                        )
                        for role in roles
                    )
                    plan = CollaborationPlan(
                        tasks,
                        CollaborationBudget(7, 3, 7, specialist_token_cap, 1, specialist_millis, 7),
                        cutoff,
                        expiry,
                    )

                def worker(task, token, meter):
                    with timing.span("worker_prepare", task.task_key):
                        token.raise_if_cancelled()
                        with lock:
                            upstream = {
                                dep: {"ref": ref_id(artifacts[dep][0]), "output": artifacts[dep][1]}
                                for dep in task.dependencies
                            }
                        inputs = {
                            **base,
                            "upstream": upstream,
                            "allowed_refs": [ref_id(source_ref)] + [item["ref"] for item in upstream.values()],
                        }
                    trace = call(task.task_key, inputs, token, specialist_deadline)
                    token.raise_if_cancelled()
                    item = output(trace)
                    if trace.get("implementation_kind") == entry_kind:
                        meter.consume(tokens=0, compute_units=1)
                    else:
                        receipt = cast(dict[str, object], trace["provider_receipt"])
                        meter.consume(tokens=cast(dict[str, int], receipt["usage"])["totalTokens"], compute_units=1)
                    missing = []
                    # Only purpose-qualified field records may satisfy a strategy requirement.
                    if task.role is AgentRoleId.STRATEGY and scoped_data:
                        missing.extend(assessment["gaps"])
                    if task.role is AgentRoleId.STRATEGY and not scoped_data:
                        requirements = snapshot.get("strategy_required_fields", ["ohlcv", "volume", "open_interest"])
                        for field in cast(list[str], requirements):
                            facts = cast(dict[str, dict[str, object]], snapshot.get("research_fields", {})).get(field)
                            if (
                                not facts
                                or facts.get("purpose") != "RESEARCH"
                                or facts.get("licensed") is not True
                                or facts.get("is_trade_data") is not True
                                or facts.get("value") is None
                                or not facts.get("source_ref")
                                or not facts.get("available_at")
                                or utc(datetime.fromisoformat(str(facts["available_at"]))) > cutoff.value
                            ):
                                missing.append(field)
                    for role, field in (
                        (AgentRoleId.PORTFOLIO, "portfolio_facts"),
                        (AgentRoleId.RISK_ANALYST, "risk_facts"),
                    ):
                        if task.role is role:
                            owner_facts = snapshot.get(field)
                            if not _owner_facts_valid(owner_facts, field, snapshot, cutoff.value):
                                missing.append(field)
                    blocked = item["decision"] != "CANDIDATE" or item["severity"] == "HIGH" or bool(missing)
                    if task.role is AgentRoleId.PRE_TRADE_CRITIC:
                        blocked = blocked or item["critic_verdict"] != "PASS"
                    status = ParallelTaskStatus.DEFERRED if blocked else ParallelTaskStatus.COMPLETED
                    artifact = _ref(task.output_kind, item, cutoff)
                    if task.output_kind not in definition_for(task.role, V3_CATALOG_VERSION).output_kinds:
                        raise ValueError("role artifact is outside catalog 1.6 contract")
                    available_refs = {ref_id(source_ref): source_ref}
                    with lock:
                        available_refs.update(
                            {ref_id(artifacts[dep][0]): artifacts[dep][0] for dep in task.dependencies}
                        )
                    evidence = tuple(available_refs[ref] for ref in cast(list[str], item["evidence_refs"]))
                    counter = tuple(available_refs[ref] for ref in cast(list[str], item["counter_evidence_refs"]))
                    structured = StructuredArtifact(
                        artifact,
                        task.role.value,
                        EntityId.deterministic("agent_run", run_id + task.task_key),
                        tuple(available_refs.values()),
                        tuple(
                            ArtifactClaim(
                                "inference", str(claim["subject"]) + ":" + str(claim["value"]), evidence, True
                            )
                            for claim in cast(list[dict[str, str]], item["claims"])
                        ),
                        tuple(cast(list[str], item["warnings"])),
                        expiry,
                    )
                    if not blocked:
                        with lock:
                            artifacts[task.task_key] = (artifact, item)
                            structured_artifacts[task.task_key] = _jsonable(asdict(structured))
                    return SpecialistOutput(
                        task.task_key,
                        task.role,
                        status,
                        None if blocked else artifact,
                        str(item["summary"]),
                        tuple(
                            StructuredClaim(str(claim["subject"]), str(claim["value"]), str(claim["scope"]), evidence)
                            for claim in cast(list[dict[str, str]], item["claims"])
                        ),
                        evidence,
                        counter,
                        tuple(cast(list[str], item["unknowns"]) + missing),
                        tuple(
                            cast(list[str], item["warnings"])
                            + (["required evidence unavailable or blocking opinion"] if blocked else [])
                        ),
                        Decimal(str(item["confidence"])),
                        expiry,
                    )

                with timing.span("fanin_wait"):
                    fan_in = StructuredParallelOrchestrator().run(plan, {role: worker for role in roles})
                result["fan_in"] = _jsonable(asdict(fan_in))
                if scoped_data:
                    result["background_research_outcome"] = {
                        item.task.task_key: {
                            "status": item.status.value,
                            "reason": item.reason,
                            "decision": cast(
                                dict[str, Any], traces.get(item.task.task_key, {}).get("output") or {}
                            ).get("decision"),
                            "summary": cast(dict[str, Any], traces.get(item.task.task_key, {}).get("output") or {}).get(
                                "summary"
                            ),
                            "binding": selected["research_binding"],
                            "gating": False,
                        }
                        for item in fan_in.executions
                        if item.task.task_key not in required_roles
                    }
                result["artifact_registry"] = {
                    ref_id(ref): {
                        "ref": _jsonable(asdict(ref)),
                        "output": item,
                        "research_binding": selected["research_binding"],
                        "structured_artifact": structured_artifacts[role],
                    }
                    for role, (ref, item) in artifacts.items()
                }
                policy_ok = (
                    self.execution_policy.get("mode") in {"ADVISOR_REQUIRED", "DETERMINISTIC"}
                    and self.execution_policy.get("registered") is True
                    and bool(self.execution_policy.get("policy_ref"))
                    and type(self.execution_policy.get("version")) is int
                    and cast(int, self.execution_policy["version"]) >= 1
                )
                if self.execution_policy.get("mode") == "ADVISOR_REQUIRED":
                    algorithms = self.execution_policy.get("registered_algorithms")
                    policy_ok = (
                        policy_ok
                        and isinstance(algorithms, list)
                        and len(algorithms) >= 2
                        and len(set(algorithms)) == len(algorithms)
                    )
                result["execution_policy"] = {
                    **self.execution_policy,
                    "implementation_kind": "DETERMINISTIC_POLICY",
                    "advisor_skipped": candidate and "execution_advisor" not in roles,
                    "qualification_scope": "RESEARCH_SHADOW_ONLY_NO_EXECUTION_AUTHORITY",
                }
                applicable_fan_in = fan_in
                unavailable_background_roles: set[str] = set()
                if scoped_data and candidate:
                    applicable_fan_in = replace(
                        fan_in,
                        executions=tuple(item for item in fan_in.executions if item.task.task_key in required_roles),
                        conflicts=tuple(
                            item
                            for item in fan_in.conflicts
                            if sum(position.role.value in required_roles for position in item.positions) >= 2
                        ),
                    )
                if scoped_data and candidate and selected_contract is not None:
                    # These nonmandatory executions are already absent from the
                    # applicable fan-in. Do not turn their technical absence into
                    # a negative market view; the full audit result is unchanged.
                    unavailable_background_roles = {
                        item.task.task_key
                        for item in fan_in.executions
                        if item.task.task_key not in required_roles
                        and traces.get(item.task.task_key, {}).get("status") != "COMPLETED"
                        and known_availability(traces.get(item.task.task_key, {}).get("availability_issue")) is not None
                    }
                blockers = (
                    applicable_fan_in.requires_pm_synthesis
                    or candidate
                    and (
                        not policy_ok
                        or learning_truncated
                        or bool(proposal_gaps)
                        or scoped_data
                        and bool(assessment["gaps"])
                    )
                )
                with timing.span("synthesis_prepare", "graph"):
                    synthesis_input = {
                        **base,
                        "expert_artifacts": result["artifact_registry"],
                        "fan_in": compact_model_fan_in(_stable_fan_in(_jsonable(asdict(applicable_fan_in)))),
                        "background_research": {
                            item.task.task_key: {"status": item.status.value, "reason": item.reason}
                            for item in fan_in.executions
                            if scoped_data
                            and item.task.task_key not in required_roles
                            and item.task.task_key not in unavailable_background_roles
                        },
                        "execution_policy": (
                            bar_review.policy_header(result["execution_policy"])
                            if bar_mode
                            else result["execution_policy"]
                        ),
                        "blocking": blockers,
                        "allowed_refs": [ref_id(source_ref)]
                        + learning_refs
                        + trade_review_refs
                        + sorted(cast(dict[str, object], result["artifact_registry"])),
                        "selected_research_binding": selected["research_binding"],
                    }
                # An explicitly observed local deadline on a required role is
                # missing mandatory evidence, not a background research veto.
                # Do not spend a final provider turn summarizing an unusable chain.
                unavailable = sorted(
                    role
                    for role in required_roles
                    if role not in artifacts
                    and traces.get(role, {}).get("status") != "COMPLETED"
                    and known_availability(traces.get(role, {}).get("availability_issue")) is not None
                )
                if unavailable:
                    local_only = all(
                        traces[role].get("timeout_classification") == "LOCAL_TRANSPORT_TIMER"
                        or traces[role].get("availability_issue") == AvailabilityIssue.LOCAL_TIMEOUT.value
                        for role in unavailable
                    )
                    result["synthesis_dispatch"] = {
                        "status": "NOT_INVOKED",
                        "implementation_kind": "DETERMINISTIC_REQUIRED_EVIDENCE_GATE",
                        "reason": "REQUIRED_MODEL_LOCAL_DEADLINE" if local_only else "REQUIRED_MODEL_UNAVAILABLE",
                        "required_roles": unavailable,
                        "research_binding": selected["research_binding"],
                    }
                    if local_only:
                        raise RequiredModelDeadlineUnavailable("Required role local deadline; no usable artifact")
                    raise RequiredModelUnavailable("Required role unavailable; no usable artifact")
                synthesis = output(call("main_synthesize", synthesis_input))
                if trade_review_inputs:
                    cast(dict[str, object], result.setdefault("trade_review_consumption", {}))["main_synthesize"] = {
                        "review_refs": trade_review_refs,
                        "judgment_explanation": synthesis["summary"],
                    }
                cast(dict[str, object], result["learning_consumption"])["main_synthesize"] = synthesis[
                    "learning_consumption"
                ]
                result["research_binding"] = synthesis["research_binding"]
                cited = set(cast(list[str], synthesis["evidence_refs"]))
                if artifacts and not cited.intersection(cast(dict[str, object], result["artifact_registry"])):
                    raise ValueError("Main synthesis did not cite expert artifact")
                if synthesis["decision"] == "CANDIDATE":
                    candidate = True
                    proposal_gaps = candidate_research_gaps(
                        snapshot,
                        synthesis["research_binding"],
                        data_contract=self.strategy_data_registry.resolve(synthesis["research_binding"])
                        if scoped_data
                        else None,
                    )
                    result["research_proposal_gaps"] = proposal_gaps
                    blockers = blockers or not required_roles <= set(artifacts) or not policy_ok or learning_truncated
                    blockers = blockers or bool(proposal_gaps)
                    if scoped_data:
                        final_assessment = self.strategy_data_registry.assess(synthesis["research_binding"], snapshot)
                        blockers = (
                            blockers
                            or bool(final_assessment["gaps"])
                            or synthesis["research_binding"] != selected["research_binding"]
                        )
                        result["strategy_data_assessment"] = final_assessment
                ready = candidate and not blockers and synthesis["decision"] == "CANDIDATE"
                result.update(
                    decision="DEFER" if blockers or candidate else synthesis["decision"],
                    summary="Shadow candidate requires ARCH-004 owner validation" if ready else synthesis["summary"],
                    candidate_ready=ready,
                    blockers=blockers,
                    evidence_refs=synthesis["evidence_refs"],
                )
        except Exception as error:
            result.update(
                decision="DEFER",
                failure_code="REQUIRED_MODEL_LOCAL_DEADLINE"
                if isinstance(error, RequiredModelDeadlineUnavailable)
                else "REQUIRED_MODEL_UNAVAILABLE"
                if isinstance(error, RequiredModelUnavailable)
                else type(error).__name__,
                candidate_ready=False,
            )
        affected = sorted(
            role
            for role in required_roles | MAIN_ROLES
            if traces.get(role, {}).get("status") != "COMPLETED"
            and known_availability(traces.get(role, {}).get("availability_issue")) is not None
        )
        if affected:
            result.update(
                evaluation_status="NOT_EVALUATED",
                decision="DEFER",
                candidate_ready=False,
                summary="必要模型本轮未完成，未形成完整市场评估；保留已完成的提案与规则记录，后续新请求独立重评。",
            )
            result["availability_roles"] = affected
        result.update(
            traces=traces,
            bindings=bindings,
            finished_at=datetime.now(UTC).isoformat(),
            graph_budget={
                "max_wall_seconds": budget.wall_seconds,
                "specialist_wall_seconds": budget.specialist_seconds,
                "main_turns": 2,
                "max_model_calls": 9,
                "max_tokens": GRAPH_AGGREGATE_TOKEN_CAP + specialist_token_cap - SPECIALIST_AGGREGATE_TOKEN_CAP,
                "specialist_max_tokens": specialist_token_cap,
                "per_call_max_tokens": TOTAL_TOKEN_CAP,
                "max_tools": 0,
            },
        )
        if budget.synthesis_reserve_seconds:
            cast(dict[str, object], result["graph_budget"]).update(
                mode=RESERVED_REVIEW_BUDGET,
                provider_dispatch_seconds=budget.dispatch_seconds,
                synthesis_reserve_seconds=budget.synthesis_reserve_seconds,
                effective_wall_seconds=effective_wall_seconds,
            )
        if specialist_token_cap > SPECIALIST_AGGREGATE_TOKEN_CAP:
            cast(dict[str, object], result["graph_budget"])["per_call_max_tokens_by_role"] = {
                role: cap for role, cap in specialist_caps.items() if cap > TOTAL_TOKEN_CAP
            }
        for main_role in MAIN_ROLES:
            main_trace = traces.get(main_role)
            if main_trace is None:
                continue
            main_cap = cast(dict[str, int | None], main_trace["budget"])["tokens"]
            if main_cap is not None and main_cap > TOTAL_TOKEN_CAP:
                graph_budget = cast(dict[str, object], result["graph_budget"])
                graph_budget["max_tokens"] = cast(int, graph_budget["max_tokens"]) + main_cap - TOTAL_TOKEN_CAP
                cast(dict[str, object], graph_budget.setdefault("per_call_max_tokens_by_role", {}))[main_role] = (
                    main_cap
                )
        selection_trace = traces.get("main_select")
        selector_uncapped = (
            selection_trace is not None and cast(dict[str, object], selection_trace["budget"])["tokens"] is None
        )
        if selector_uncapped:
            graph_budget = cast(dict[str, object], result["graph_budget"])
            # A finite graph sum would silently reinstate the removed selector cap.
            bounded_cap = cast(int, graph_budget["max_tokens"]) - TOTAL_TOKEN_CAP
            graph_budget.update(
                max_tokens=None,
                bounded_calls_max_tokens=bounded_cap,
                uncapped_roles=["main_select"],
                aggregate_basis="BOUNDED_CALLS_EXCLUDE_EXPLICITLY_UNCAPPED_MAIN_SELECT",
            )
            by_role = cast(dict[str, object], graph_budget.setdefault("per_call_max_tokens_by_role", {}))
            by_role["main_select"] = None
        provider_traces = {
            role: trace for role, trace in traces.items() if trace.get("implementation_kind") != entry_kind
        }
        counts = {role: _observed_tokens(trace) for role, trace in provider_traces.items()}
        result["usage"] = {
            "tokens_including_checkpoint_receipts": sum(count or 0 for count in counts.values()),
            "new_provider_turns": sum(not bool(trace["checkpoint_reused"]) for trace in provider_traces.values()),
            "reused_provider_turns": sum(bool(trace["checkpoint_reused"]) for trace in provider_traces.values()),
            "tokens_new_observed": sum(
                counts[role] or 0 for role, trace in provider_traces.items() if not trace["checkpoint_reused"]
            ),
            "unknown_usage_receipts": [role for role, count in counts.items() if count is None],
        }
        if selector_uncapped:
            usage_report = cast(dict[str, object], result["usage"])
            usage_report["main_select_tokens_observed"] = counts.get("main_select")
            usage_report["bounded_calls_tokens_observed"] = sum(
                count or 0 for role, count in counts.items() if role != "main_select"
            )
        if scoped_data and result.get("candidate_ready"):
            binding_failures = [
                item for item in binding_failures if item["role"] in required_roles or item["role"] in MAIN_ROLES
            ]
        if binding_failures:
            primary = binding_failures[0]
            result.update(
                decision="DEFER",
                failure_code=primary["code"],
                candidate_ready=False,
                failure_context={"stage": "QUALIFICATION_RESOLVE", "role": primary["role"]},
                qualification_failures=sorted(binding_failures, key=lambda item: item["role"]),
            )
        with timing.span("final_validation"):
            binding_valid = self.validate_result(result, snapshot, datetime.now(UTC))
        if not binding_valid:
            result.update(decision="DEFER", candidate_ready=False, binding_validation="CHANGED_OR_UNAVAILABLE")
            if not binding_failures:
                result["failure_code"] = "PROFILE_CHANGED"
        if monotonic() >= graph_deadline:
            result.update(decision="DEFER", failure_code="GRAPH_DEADLINE", candidate_ready=False)
        if deterministic_entry is not None:
            result["summary"] = bar_review.chinese_summary(snapshot, deterministic_entry, result)
        # Late cancelled worker completions cannot mutate the returned checkpoint.
        result["stage_timing"] = timing.freeze()
        return json.loads(canonical(result))


def _jsonable(value):
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (datetime, Decimal)):
        return str(value)
    if hasattr(value, "hex"):
        return str(value)
    return value


def _stable_fan_in(value):
    # Elapsed time differs on checkpoint replay; it is audit metadata, not new evidence.
    if isinstance(value, dict):
        return {key: (0 if key == "wall_millis" else _stable_fan_in(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [_stable_fan_in(item) for item in value]
    return value


def _owner_facts_valid(value: object, field: str, snapshot: Mapping[str, object], cutoff: datetime) -> bool:
    if not isinstance(value, dict):
        return False
    try:
        if (
            value.get("owner") != "deterministic_domain"
            or not value.get("source_ref")
            or value.get("schema_version") != "owner-research-snapshot-v1"
            or value.get("account_id") != snapshot["account_id"]
            or value.get("decision_scope") != snapshot["decision_scope"]
            or not 0 <= (cutoff - utc(datetime.fromisoformat(value["as_of"]))).total_seconds() <= 30
            or utc(datetime.fromisoformat(value["available_at"])) > cutoff
        ):
            return False
        amounts = ("cash", "equity") if field == "portfolio_facts" else ("reserved_risk", "available_risk")
        if any(
            not isinstance(value.get(key), str) or not Decimal(value[key]).is_finite() or Decimal(value[key]) < 0
            for key in amounts
        ):
            return False
        if field == "portfolio_facts":
            return isinstance(value.get("positions"), list) and isinstance(value.get("exposures"), dict)
        return value.get("risk_status") == "APPROVE" and isinstance(value.get("limits"), dict) and bool(value["limits"])
    except KeyError, TypeError, ValueError, ArithmeticError:
        return False


def _observed_tokens(trace: Mapping[str, object]) -> int | None:
    receipt = trace.get("provider_receipt")
    if not isinstance(receipt, dict) or not isinstance(receipt.get("usage"), dict):
        return None
    usage = receipt["usage"]
    if (
        any(type(usage.get(key)) is not int or usage[key] < 0 for key in ("inputTokens", "outputTokens", "totalTokens"))
        or usage["inputTokens"] + usage["outputTokens"] != usage["totalTokens"]
    ):
        return None
    return usage["totalTokens"]


def _turn_timeout(profile_timeout: int, remaining_seconds: float) -> int:
    """Narrow a qualified profile budget to the enclosing graph/fan-in deadline."""
    timeout = min(profile_timeout, int(remaining_seconds))
    if timeout < 1:
        raise TimeoutError("no bounded provider time remains")
    return timeout
