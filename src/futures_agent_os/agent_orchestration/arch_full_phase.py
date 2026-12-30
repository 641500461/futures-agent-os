"""Qualified complete-plan proposal phase; never an execution authority.

Provider calls run outside transactions. Only fenced checkpoint traces and
independent review artifacts are written; the canonical owner rechecks facts.
"""

from __future__ import annotations

from .arch_model_budget import CURRENT_TOTAL_TOKEN_CAP, model_budget_policy, token_budget_warnings

from futures_agent_os.adapters.provider_environment import (
    VERSION as ENVIRONMENT_VERSION,
    empty_tool_environment_binding,
)

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import UUID

from jsonschema import validate  # type: ignore[import-untyped]
from sqlalchemy import Engine, text

from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from .arch_experts import (
    PostgresExpertJournal,
    RESERVED_REVIEW_BUDGET,
    _observed_tokens,
    _owner_facts_valid,
    _valid_binding,
)
from .registry_activation import activation_is_current
from .runner_identity import runner_identity
from .arch_shadow import canonical, digest, utc
from .full_plan_reviews import record_full_plan_review
from .v3_durable import StageCommand, TriggerOrigin, WorkflowStage

VERSION = "arch007-full-phase/1"
ROLES = ("strategy_plan", "pre_trade_critic", "portfolio", "risk", "main_plan")
REVIEW_ROLES = ROLES[1:4]


def _validate_entry_intent(intent: FullTradeIntent, signal: dict[str, Any], now: datetime) -> None:
    plan = intent.plan
    if (
        plan.direction.value != signal["direction"]
        or plan.quantity > Decimal(signal["quantity"])
        or intent.target_risk > Decimal(signal["estimated_stressed_stop_loss_cny"])
        or plan.protection.max_loss > Decimal(signal["estimated_stressed_stop_loss_cny"])
        or not Decimal(signal["entry_lower"]) <= intent.entry_lower <= plan.entry_price
        or not plan.entry_price <= intent.entry_upper <= Decimal(signal["entry_upper"])
        or plan.protection.stop_price != Decimal(signal["stop"])
        or plan.protection.take_profit_price != Decimal(signal["target"])
        or plan.protection.time_limit_at is None
        or not now < plan.protection.time_limit_at.value <= utc(datetime.fromisoformat(signal["exit_deadline"]))
    ):
        raise ValueError("FULL_PLAN_DIFFERS_FROM_TRIGGERED_ENTRY")


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def intent_schema():
    string = {"type": "string"}
    nullable = {"type": ["string", "null"]}
    protection = _object(
        {
            **{
                k: string for k in ("intent_id", "stop_price", "max_loss", "created_at", "schema_version", "source_ref")
            },
            "version": {"type": "integer"},
            "take_profit_price": nullable,
            "time_limit_at": nullable,
        }
    )
    plan = _object(
        {
            **{
                k: string
                for k in (
                    "plan_id",
                    "account_id",
                    "instrument",
                    "strategy_ref",
                    "action",
                    "direction",
                    "quantity",
                    "entry_price",
                    "thesis",
                    "invalidation",
                    "snapshot_ref",
                    "expires_at",
                    "status",
                    "created_at",
                    "schema_version",
                    "source_ref",
                )
            },
            "version": {"type": "integer"},
            "evidence_refs": {"type": "array", "items": string},
            "protection": protection,
        }
    )
    return _object(
        {
            "plan": plan,
            **{
                k: string
                for k in (
                    "schema_version",
                    "entry_lower",
                    "entry_upper",
                    "target_risk",
                    "entry_kind",
                    "protection_kind",
                )
            },
            "thesis_predicate": _object(
                {"metric": string, "operator": string, "threshold": string, "version": {"type": "integer"}}
            ),
        }
    )


def schema(role: str):
    if role not in ROLES:
        raise ValueError("unknown full phase role")
    return _object(
        {
            "decision": {"type": "string", "enum": ["FULL_PLAN", "NO_TRADE", "DEFER"]},
            "reason": {"type": "string", "minLength": 1, "maxLength": 2000},
            "intent": {"anyOf": [intent_schema(), {"type": "null"}]},
            "subject_sha256": {"type": "string"},
            "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 64},
            "verdict": {"type": "string", "enum": ["PASS", "REVISE", "REJECT", "DEFER"]},
            "severity": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH"]},
            "unresolved": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
        }
    )


def prompt(role: str) -> str:
    missions = {
        "strategy_plan": "Propose the complete economic intent only from the supplied qualified candidate and owner research facts. Include absolute structure stop, entry band, exit/time limit, target risk and replayable thesis predicate. Do not produce reviewer references. Quantity is a requested upper bound, never owner sizing. Return intent only for FULL_PLAN, otherwise null.",
        "pre_trade_critic": "Independently challenge the entire supplied economic subject: leakage, counter evidence, structure stop, exits, costs and robustness.",
        "portfolio": "Independently review the entire supplied economic subject against supplied actual owner portfolio facts and concentration. Missing portfolio facts require DEFER.",
        "risk": "Independently review the entire supplied economic subject against supplied actual owner risk facts and tail/model risk. Never grant risk authority. Missing risk facts require DEFER.",
        "main_plan": "Synthesize the exact supplied subject and all three independent review artifacts. FULL_PLAN requires all PASS, no HIGH severity, no unresolved findings. Copy subject_sha256 exactly. Never modify the economic subject or impersonate reviewers.",
    }
    return f"{VERSION}; role={role}. {missions[role]} Use only supplied frozen PIT sources. Sampled quotes are not OHLCV, volume or OI. Never invent facts or turn missing data into a trade. Preserve exact research_binding strategy/version/scope/horizon and learned REJECT restrictions. No live trading or execution authority. No tools, files, shell, web, MCP, skills or delegation. Cite only allowed_refs. Review/Main output intent=null and exact subject_sha256. For missing evidence use DEFER/verdict DEFER and explicit unresolved findings; never force FULL_PLAN for qualification. Return only the exact JSON schema."


@dataclass(frozen=True)
class FullPhaseProfile:
    role: str
    runner_binary: str
    revision: int = 1
    # Keep the legacy constructor default; new qualifications choose their model explicitly.
    model: str = "gpt-6.1-sol"
    effort: str = "low"
    timeout_seconds: int = 60
    max_tokens: int = CURRENT_TOTAL_TOKEN_CAP

    def payload(self):
        if (
            self.role not in ROLES
            or self.model not in {"gpt-6.1-sol", "gpt-6.2-sol"}
            or self.effort != "low"
            or type(self.revision) is not int
            or self.revision < 1
            or not 1 <= self.timeout_seconds <= 60
            or type(self.max_tokens) is not int
            or not 1 <= self.max_tokens <= CURRENT_TOTAL_TOKEN_CAP
            or not Path(self.runner_binary).is_absolute()
        ):
            raise ValueError("unsupported full phase profile")
        return {
            "config": asdict(self),
            "provider": "codex_app_server",
            "prompt_binding": f"{VERSION}.{self.role}",
            "prompt_sha256": digest(prompt(self.role)),
            "schema_binding": VERSION,
            "schema_sha256": digest(schema(self.role)),
            "toolset_binding": f"{VERSION}.empty.{ENVIRONMENT_VERSION}",
            "toolset_sha256": digest({"tools": [], "provider_environment": empty_tool_environment_binding()}),
            "provider_environment": empty_tool_environment_binding(),
            "model_budget_policy": model_budget_policy(self.role, self.max_tokens),
            **runner_identity(self.runner_binary),
        }


def invoke(profile: FullPhaseProfile, context: dict[str, Any], transport, *, timeout_seconds: int | None = None):
    identity = profile.payload()
    timeout = min(profile.timeout_seconds, timeout_seconds if timeout_seconds is not None else profile.timeout_seconds)
    if timeout < 1:
        raise TimeoutError("full phase deadline exhausted")
    start = datetime.now(UTC)
    trace = {
        "profile": identity,
        "profile_sha256": digest(identity),
        "input": context,
        "input_sha256": digest(context),
        "started_at": start.isoformat(),
        "deadline": (start + timedelta(seconds=timeout)).isoformat(),
        "budget": {"tokens": profile.max_tokens, "tools": 0, "wall_seconds": timeout},
        "implementation_kind": "LLM_PROVIDER",
        "tool_calls": [],
    }
    try:
        receipt = dict(
            transport(
                {
                    "model": profile.model,
                    "effort": profile.effort,
                    "runner_binary": profile.runner_binary,
                    "instructions": prompt(profile.role),
                    "developer_instructions": prompt(profile.role),
                    "input": canonical(context),
                    "tools": (),
                    "expected_provider_environment": identity["provider_environment"],
                    "model_budget_policy": identity["model_budget_policy"],
                    "output_schema": schema(profile.role),
                    "timeout_seconds": timeout,
                }
            )
        )
        trace["provider_receipt"] = receipt
        if any(
            receipt.get(k) != v
            for k, v in {
                "status": "completed",
                "timed_out": False,
                "model": profile.model,
                "reasoning_effort": profile.effort,
                "model_provider": "openai",
                "provider_response_observed": True,
                "reroutes": [],
                "dynamic_calls": [],
                "server_requests": [],
            }.items()
        ):
            raise ValueError("exact provider receipt or empty tool policy failed")
        kinds = receipt.get("item_types")
        if (
            not isinstance(kinds, list)
            or "agentMessage" not in kinds
            or not set(kinds) <= {"userMessage", "agentMessage", "reasoning"}
        ):
            raise ValueError("invalid provider items")
        tokens = _observed_tokens(trace)
        if tokens is None or tokens > profile.max_tokens:
            raise ValueError("invalid usage or token budget exceeded")
        usage = receipt["usage"]
        for key, ceiling in (
            ("cachedInputTokens", "inputTokens"),
            ("cacheWriteInputTokens", "inputTokens"),
            ("reasoningOutputTokens", "outputTokens"),
        ):
            if key in usage and (type(usage[key]) is not int or not 0 <= usage[key] <= usage[ceiling]):
                raise ValueError("invalid optional usage")
        trace["token_budget_warnings"] = token_budget_warnings(
            profile.role, usage, context, max_tokens=profile.max_tokens
        )
        finals = receipt.get("final_texts")
        if not isinstance(finals, list) or len(finals) != 1:
            raise ValueError("unique final required")
        output = json.loads(finals[0])
        validate(output, schema(profile.role))
        if not set(output["evidence_refs"]) <= set(context["allowed_refs"]):
            raise ValueError("unknown output source")
        if profile.role != "strategy_plan" and (
            output["intent"] is not None or output["subject_sha256"] != context.get("subject_sha256", "")
        ):
            raise ValueError("review or Main changed full economic subject")
        if output["decision"] == "FULL_PLAN" and (
            output["verdict"] != "PASS" or output["severity"] == "HIGH" or output["unresolved"]
        ):
            raise ValueError("blocking opinion cannot support plan")
        if profile.role == "strategy_plan" and ((output["intent"] is not None) != (output["decision"] == "FULL_PLAN")):
            raise ValueError("strategy full intent missing or inappropriate")
        if (datetime.now(UTC) - start).total_seconds() > timeout:
            raise TimeoutError("provider exceeded deadline")
        trace.update(status="COMPLETED", output=output)
    except Exception as error:
        trace.update(status="DEFERRED", failure_code=type(error).__name__)
    trace["finished_at"] = datetime.now(UTC).isoformat()
    return trace


def full_plan_contract_input(
    inputs: dict[str, Any], snapshot: dict[str, Any], execution_policy: dict[str, Any]
) -> dict[str, Any]:
    """Expose existing domain wire constraints in current ten-contract inputs only."""
    from .universe_authority import INSTRUMENTS
    from futures_agent_os.reference_market_data.proposal_reference import protection_capabilities

    result = dict(inputs)
    if (
        execution_policy.get("scope") == "TEN_CONTRACT_LOCAL_SIMULATION_ONLY"
        and snapshot.get("decision_scope") == "main-lh-i-simulation"
        and snapshot.get("instrument") in INSTRUMENTS
    ):
        capabilities = protection_capabilities()
        result["full_plan_contract"] = {
            "version": "ten-simulation-full-intent-format/1",
            "purpose": "Existing wire constraints only; no execution authority or permission to invent economic facts",
            "fixed_strings": {
                "schema_version": "arch-full-trade-intent/1",
                "plan.action": "OPEN",
                "entry_kind": capabilities["entry_kind"],
                "protection_kind": capabilities["protection_kind"],
            },
            "wire_conventions": {
                "plan.schema_version": "1.0",
                "plan.protection.schema_version": "1.0",
                "plan.status": "DRAFT",
                "meaning": "Current proposal defaults, not the complete set accepted by hydration",
            },
            "identities": {
                "plan.plan_id": "trade_plan_<canonical lowercase UUIDv7>; proposal identity only",
                "plan.protection.intent_id": "protection_intent_<canonical lowercase UUIDv7>; proposal identity only",
                "account_id": "Copy supplied account_id exactly; never create account or authority identity",
                "binding": "Copy supplied instrument and strategy_ref; preserve research_binding strategy/version/scope/horizon",
            },
            "types": {
                "numbers": "Finite positive decimal strings for quantity, prices, max_loss, target_risk and entry bands; no units or explanatory prose",
                "direction": ["LONG", "SHORT"],
                "versions": "plan.version, plan.protection.version and thesis_predicate.version are integers >=1; no exact value 1 requirement. Thesis predicate threshold is a finite decimal string, not necessarily positive",
            },
            "time": {
                "snapshot_at": snapshot.get("snapshot_at"),
                "source_valid_until": inputs.get("source_valid_until"),
                "format": "Timezone-aware ISO 8601 strings; created_at cannot be future at owner submission",
                "ordering": "expires_at after plan.created_at and still future at submission; optional time_limit_at after protection.created_at and still future",
                "source_ceiling": "Source validity/phase and triggered_entry expiry remain strict upper bounds; do not extend them",
            },
            "references": {
                "plan.evidence_refs": "Nonempty array of bare lowercase 64-hex SHA256 values selected only from allowed_refs; artifact strings are not bare hashes",
                "source_ref": "Nonempty whitespace-free source reference grounded in supplied sources",
                "review_refs": "Do not create review refs or reviewer authority; coordinator supplies them after independent reviews",
            },
            "review_response": {
                "intent": "For pre_trade_critic, portfolio, risk and main_plan output JSON null, never the string null and never an economic intent copy",
                "subject_sha256": "For every non-strategy_plan role copy the supplied subject_sha256 exactly as a JSON string; do not recompute or change it",
                "sources": "Each independent full-plan reviewer supporting FULL_PLAN must include every economic_intent.plan.evidence_refs value in its outer evidence_refs; cite only allowed_refs",
                "main_sources": "main_plan supporting FULL_PLAN must include all supplied review_refs values in outer evidence_refs",
                "judgment": "These are receipt format requirements only, never a reason for PASS. Independently choose PASS, REVISE, REJECT or DEFER from evidence; preserve unresolved findings and severity",
            },
            "thesis_predicate": {
                "metrics": capabilities["thesis_predicate_metrics"],
                "operators": capabilities["thesis_predicate_operators"],
                "support": "Choose predicate only when grounded in supplied strategy evidence; absent evidence requires DEFER",
            },
            "economics": capabilities["constraints"] + capabilities["risk_caveats"],
            "entry_semantics": "MARKET_WITHIN_BAND is an immediate market proposal conditional only on the owner checking the current book inside the stated band. It cannot encode a pending future breakout, retest, extra observation or confirmation. Never silently remove an upstream future condition, change direction or enlarge risk to fit this entry type; if the supplied evidence does not already support the executable proposal, DEFER. Unknown future prices cannot be guessed.",
            "triggered_entry": "When supplied, preserve direction, stop and target, stay inside entry band and do not exceed quantity, stressed risk or exit deadline",
            "unavailable_action": "Return DEFER with intent=null if evidence cannot support a legal complete economic plan; never manufacture facts or force a trade",
        }
        if inputs.get("parent_run_id") and inputs.get("candidate_sha256"):
            # Proposal labels only: no authority/economic facts. The complete
            # subject includes these IDs and cannot be used as its own seed.
            seed = canonical({"run": inputs["parent_run_id"], "candidate": inputs["candidate_sha256"]})
            result["full_plan_contract"]["proposal_identity"] = {
                "plan.plan_id": str(EntityId.deterministic("trade_plan", seed)),
                "plan.protection.intent_id": str(EntityId.deterministic("protection_intent", seed)),
            }
    return result


class FullPhaseRegistry:
    def __init__(self, path: Path):
        self.path = path

    def resolve(self, role, *, account_id, decision_scope, strategy_ref, now):
        root = json.loads(self.path.read_text())
        active = root["activation"]
        if (
            active["mode"] != "SIMULATION_PROPOSAL_ONLY"
            or active["account_id"] != account_id
            or active["decision_scope"] != decision_scope
            or active["strategy_ref"] != strategy_ref
            or not activation_is_current(active, now)
        ):
            raise ValueError("full phase activation not applicable")
        if set(root["profiles"]) != set(ROLES) or active["profiles_sha256"] != digest(
            {r: e["qualification"]["profile_sha256"] for r, e in root["profiles"].items()}
        ):
            raise ValueError("full phase roles or activation binding changed")
        entry = root["profiles"][role]
        profile = FullPhaseProfile(**entry["config"])
        q = entry["qualification"]
        payload = profile.payload()
        if (
            profile.role != role
            or q["status"] != "COMPLETED"
            or q["profile_sha256"] != digest(payload)
            or digest(q["input"]) != q["input_sha256"]
        ):
            raise ValueError("full phase qualification binding changed")
        replay = invoke(profile, q["input"], lambda request: q["provider_receipt"])
        if replay["status"] != "COMPLETED" or replay["output"] != q["output"]:
            raise ValueError("full phase qualification receipt invalid")
        return profile, payload


class FullPhaseCoordinator:
    def __init__(self, engine: Engine, registry_path: Path, transport, execution_policy=None):
        self.engine, self.registry, self.transport = engine, FullPhaseRegistry(registry_path), transport
        self.execution_policy = json.loads(canonical(execution_policy)) if execution_policy is not None else None

    def ready(self, *, account_id: str, decision_scope: str, strategy_ref: str, now: datetime) -> bool:
        try:
            for role in ROLES:
                self.registry.resolve(
                    role, account_id=account_id, decision_scope=decision_scope, strategy_ref=strategy_ref, now=now
                )
            return True
        except KeyError, ValueError, OSError, subprocess.SubprocessError, TypeError:
            return False

    def run(
        self,
        *,
        run_id: UUID,
        snapshot: dict[str, Any],
        candidate: dict[str, Any],
        account_id: EntityId,
        strategy_ref: str,
        decision_scope: str,
        now: datetime,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "decision": "DEFER",
            "intent": None,
            "reason": "FULL_PHASE_UNAVAILABLE",
            "profile_versions_hash": "",
            "trace_refs": [],
        }
        started = monotonic()
        traces: dict[str, Any] = {}
        versions = {}
        entry_signal = None
        source_expiry = None
        source_valid_until = None
        try:
            from . import bar_review

            bar_mode = bar_review.enabled(self.execution_policy or {})
            scope = {"account_id": str(account_id), "strategy_ref": strategy_ref, "decision_scope": decision_scope}
            for role in ROLES:
                p, identity = self.registry.resolve(role, **scope, now=now)
                versions[role] = digest(identity)
            result["profile_versions_hash"] = digest(versions)
            if (
                candidate.get("candidate_ready") is not True
                or candidate.get("snapshot_sha256") != digest(snapshot)
                or not _valid_binding(candidate.get("research_binding"))
            ):
                raise ValueError("QUALIFIED_CANDIDATE_REQUIRED")
            if bar_mode or candidate["research_binding"]["strategy_version"] == bar_review.VERSION:
                if not bar_mode or "strategy_data_policy_sha256" not in candidate:
                    raise ValueError("BAR_REVIEW_POLICY_REQUIRED")
            if (
                self.execution_policy is not None
                and self.execution_policy.get("review_budget_mode") == RESERVED_REVIEW_BUDGET
            ):
                source_expiry = utc(datetime.fromisoformat(snapshot["snapshot_at"])) + timedelta(minutes=5)
                if now >= source_expiry:
                    raise ValueError("RESEARCH_SOURCE_EXPIRED")
                source_valid_until = source_expiry
                if "phase_end" in snapshot:
                    source_valid_until = min(source_valid_until, utc(datetime.fromisoformat(snapshot["phase_end"])))
                if now >= source_valid_until:
                    raise ValueError("RESEARCH_SOURCE_PHASE_CLOSED")
            required = {"market_regime", "research", "strategy", "pre_trade_critic", "portfolio", "risk_analyst"}
            if "strategy_data_policy_sha256" in candidate:
                from .strategy_data_requirements import StrategyDataRegistry

                if self.execution_policy is None or candidate["strategy_data_policy_sha256"] != digest(
                    self.execution_policy
                ):
                    raise ValueError("TRUSTED_STRATEGY_DATA_POLICY_REQUIRED")
                assessment = StrategyDataRegistry.from_policy(self.execution_policy).assess(
                    candidate["research_binding"], snapshot
                )
                if assessment["gaps"] or assessment != candidate.get("strategy_data_assessment"):
                    raise ValueError("CURRENT_STRATEGY_DATA_REQUIREMENTS_UNSATISFIED")
                required = set(assessment["required_roles"])
                if bar_review.configured(snapshot, self.execution_policy):
                    prefix = "BAR" if bar_mode else "LH"
                    if candidate["research_binding"] != bar_review.binding(snapshot, self.execution_policy):
                        raise ValueError(prefix + "_ENTRY_BINDING_MISMATCH")
                    scan = bar_review.evaluate(snapshot, self.execution_policy, assessment)
                    entry_signal = scan["candidate"]
                    if entry_signal is None or candidate.get("deterministic_entry") != scan:
                        raise ValueError(prefix + "_TRIGGERED_ENTRY_REQUIRED")
                    if bar_mode:
                        trace = candidate.get("traces", {}).get("strategy", {})
                        if trace.get("implementation_kind") != bar_review.KIND or trace.get("output", {}).get(
                            "deterministic_entry"
                        ) != bar_review.projection(entry_signal):
                            raise ValueError("BAR_STRATEGY_EVIDENCE_REQUIRED")
                    entry_expiry = utc(datetime.fromisoformat(entry_signal["expires_at"]))
                    if now >= entry_expiry:
                        raise ValueError(prefix + "_TRIGGERED_ENTRY_EXPIRED")
                    source_valid_until = min(source_valid_until, entry_expiry) if source_valid_until else entry_expiry
            elif self.execution_policy is not None and "strategy_data_contracts" in self.execution_policy:
                raise ValueError("VERSIONED_STRATEGY_DATA_ASSESSMENT_REQUIRED")
            traces003 = candidate.get("traces", {})
            artifacts003 = candidate.get("artifact_registry", {})
            kinds003 = {item.get("ref", {}).get("artifact_kind") for item in artifacts003.values()}
            if (
                not required <= set(traces003)
                or any(traces003[r].get("status") != "COMPLETED" for r in required)
                or not {
                    "market_regime": "market_state_assessment",
                    "research": "evidence_synthesis",
                    "strategy": "strategy_candidate",
                    "pre_trade_critic": "pre_trade_critique",
                    "portfolio": "portfolio_proposal",
                    "risk_analyst": "risk_assessment",
                    "execution_advisor": "execution_recommendation",
                }.keys()
                >= required
                or not {
                    dict(
                        market_regime="market_state_assessment",
                        research="evidence_synthesis",
                        strategy="strategy_candidate",
                        pre_trade_critic="pre_trade_critique",
                        portfolio="portfolio_proposal",
                        risk_analyst="risk_assessment",
                        execution_advisor="execution_recommendation",
                    )[role]
                    for role in required
                }
                <= kinds003
            ):
                raise ValueError("REQUIRED_CANDIDATE_ARTIFACT_MISSING")
            if (
                snapshot.get("account_id") not in {str(account_id), str(account_id.value)}
                or snapshot.get("decision_scope") != decision_scope
            ):
                raise ValueError("SNAPSHOT_ACCOUNT_SCOPE_MISMATCH")
            binding = candidate["research_binding"]
            if binding["strategy_ref"] != strategy_ref or binding["scope"] != {
                "instrument": snapshot["instrument"],
                "decision_scope": decision_scope,
            }:
                raise ValueError("CANDIDATE_SCOPE_MISMATCH")
            if not all(
                _owner_facts_valid(
                    snapshot.get(field), field, snapshot, utc(datetime.fromisoformat(snapshot["snapshot_at"]))
                )
                for field in ("portfolio_facts", "risk_facts")
            ):
                raise ValueError("OWNER_RESEARCH_FACTS_REQUIRED")
            with self.engine.connect() as con:
                row = (
                    con.execute(
                        text(
                            "SELECT lease_owner,fencing_token,lease_expires_at,clock_timestamp() AS now FROM agent_checkpoint.v3_autonomy_workflow_run WHERE run_id=:run"
                        ),
                        {"run": run_id},
                    )
                    .mappings()
                    .one()
                )
            if row["lease_expires_at"] is None or row["lease_expires_at"] <= row["now"]:
                raise ValueError("WORKFLOW_LEASE_EXPIRED")
            command = StageCommand(
                run_id,
                WorkflowStage.OPPORTUNITY_SCAN,
                "arch007-full-phase",
                TriggerOrigin.SYSTEM,
                (),
                row["fencing_token"],
                row["lease_owner"],
            )
            deadline = min(now + timedelta(seconds=150), row["lease_expires_at"])
            if source_valid_until is not None:
                deadline = min(deadline, source_valid_until)
            journal = PostgresExpertJournal(self.engine, command, deadline)
            from futures_agent_os.agent_orchestration.research_model_view import (
                research_model_view,
                simulation_model_summary,
                uses_direct_strategy,
            )

            model_view = (
                simulation_model_summary
                if uses_direct_strategy(snapshot, self.execution_policy or {})
                else research_model_view
            )
            base = {
                "snapshot": (
                    simulation_model_summary(snapshot, full_snapshot_ref=digest(snapshot), bar_review=True)
                    if bar_mode
                    else model_view(snapshot, full_snapshot_ref=digest(snapshot))
                ),
                # Receipt/qualification/checkpoint inputs are already retained in
                # the upstream journal. Supply economic artifacts, not recursive
                # copies of every historical provider input, to the next model.
                "candidate": {
                    **{
                        key: candidate.get(key)
                        for key in (
                            "candidate_ready",
                            "decision",
                            "summary",
                            "blockers",
                            "research_binding",
                            "execution_policy",
                            "evidence_refs",
                        )
                    },
                    "artifact_registry": {
                        ref: {"ref": item["ref"], "output": item.get("output")} for ref, item in artifacts003.items()
                    },
                    "conflicts": candidate.get("fan_in", {}).get("conflicts", []),
                },
                "candidate_sha256": digest(candidate),
                "research_binding": binding,
                "account_id": str(account_id),
                "strategy_ref": strategy_ref,
                "decision_scope": decision_scope,
                "parent_run_id": str(run_id),
                "allowed_refs": [digest(snapshot), digest(candidate)],
            }
            base["allowed_refs"] += sorted(candidate.get("artifact_registry", {}))
            if bar_mode:
                base["candidate"]["execution_policy"] = bar_review.policy_header(candidate["execution_policy"])
            if entry_signal is not None:
                base["triggered_entry"] = bar_review.projection(entry_signal) if bar_mode else entry_signal
            if source_expiry is not None and source_valid_until is not None:
                base["source_expires_at"] = source_expiry.isoformat()
                base["source_valid_until"] = source_valid_until.isoformat()

            base = full_plan_contract_input(base, snapshot, self.execution_policy or {})

            def call(role, context):
                profile, identity = self.registry.resolve(role, **scope, now=datetime.now(UTC))
                if digest(identity) != versions[role]:
                    raise ValueError("PROFILE_CHANGED")
                request = digest({"profile": identity, "input": context})
                key = "arch007:" + role
                saved = journal.get(key, request)
                remaining = min(145 - (monotonic() - started), (deadline - datetime.now(UTC)).total_seconds() - 2)
                if remaining < 1:
                    raise TimeoutError("FULL_PHASE_DEADLINE")
                trace = saved or invoke(
                    profile, context, self.transport, timeout_seconds=min(profile.timeout_seconds, int(remaining))
                )
                if saved is None:
                    journal.put(key, request, trace)
                traces[role] = trace
                if trace["status"] != "COMPLETED":
                    raise ValueError("REQUIRED_FULL_ROLE_FAILED:" + role)
                return trace["output"]

            if bar_mode:
                from .bar_intent import from_signal

                if entry_signal is None:
                    raise ValueError("BAR_TRIGGERED_ENTRY_REQUIRED")
                intent = from_signal(entry_signal, account_id, snapshot, base)
            else:
                strategy = call("strategy_plan", base)
                if strategy["decision"] != "FULL_PLAN":
                    result.update(decision=strategy["decision"], reason=strategy["reason"])
                    return result
                payload = {
                    **strategy["intent"],
                    "critic_ref": "pending:critic",
                    "portfolio_ref": "pending:portfolio",
                    "risk_analysis_ref": "pending:risk",
                    "critic_plan_hash": "",
                }
                intent = FullTradeIntent.hydrate(payload)
            if entry_signal is not None:
                _validate_entry_intent(intent, entry_signal, datetime.now(UTC))
            if source_valid_until is not None:
                # Fixed snapshot time, not model text or recovery wall time, owns
                # the upper bound. Independent reviewers see the capped economics.
                intent = replace(
                    intent,
                    plan=replace(
                        intent.plan,
                        expires_at=RecordedAt.from_datetime(min(intent.plan.expires_at.value, source_valid_until)),
                    ),
                )
            if (
                intent.plan.account_id != account_id
                or intent.plan.strategy_ref != strategy_ref
                or intent.plan.instrument != snapshot["instrument"]
                or intent.entry_kind != "MARKET_WITHIN_BAND"
                or intent.protection_kind != "ABSOLUTE_PRICE"
                or intent.plan.expires_at.value <= datetime.now(UTC)
            ):
                raise ValueError("FULL_PLAN_SCOPE_OR_EXPIRY_INVALID")
            if not set(intent.plan.evidence_refs) <= set(base["allowed_refs"]):
                raise ValueError("FULL_PLAN_UNGROUNDED_EVIDENCE")
            subject = intent.review_subject
            review_input: dict[str, Any] = {
                **base,
                "economic_intent": {
                    key: value
                    for key, value in intent.payload().items()
                    if key not in {"critic_ref", "portfolio_ref", "risk_analysis_ref", "critic_plan_hash"}
                }
                if bar_mode or source_valid_until is not None
                else strategy["intent"],
                "subject_sha256": subject,
                "plan_sha256": intent.plan.plan_hash,
            }
            with ThreadPoolExecutor(max_workers=3) as pool:
                futures = {role: pool.submit(call, role, review_input) for role in REVIEW_ROLES}
                reviews = {role: future.result() for role, future in futures.items()}
            if any(
                r["decision"] != "FULL_PLAN" or r["verdict"] != "PASS" or r["severity"] == "HIGH" or r["unresolved"]
                for r in reviews.values()
            ):
                raise ValueError("INDEPENDENT_FULL_REVIEW_BLOCKED")
            if any(not set(intent.plan.evidence_refs) <= set(review["evidence_refs"]) for review in reviews.values()):
                raise ValueError("REVIEW_MISSING_PLAN_SOURCES")
            refs = {
                role: "arch007-review:" + digest({"run": str(run_id), "role": role, "trace": traces[role]})
                for role in REVIEW_ROLES
            }
            # Stable timestamps come from committed traces, so recovery is byte-identical.
            with self.engine.begin() as con:
                locked = (
                    con.execute(
                        text(
                            "SELECT lease_owner,fencing_token,lease_expires_at,clock_timestamp() AS now FROM agent_checkpoint.v3_autonomy_workflow_run WHERE run_id=:run FOR UPDATE"
                        ),
                        {"run": run_id},
                    )
                    .mappings()
                    .one()
                )
                if (
                    locked["lease_owner"] != command.lease_owner
                    or locked["fencing_token"] != command.fencing_token
                    or locked["lease_expires_at"] <= locked["now"]
                    or locked["now"] >= deadline
                ):
                    raise ValueError("FULL_REVIEW_STALE_WRITER")
                for role, review in reviews.items():
                    trace = traces[role]
                    record_full_plan_review(
                        con,
                        artifact_ref=refs[role],
                        content={
                            "schema_version": "arch-full-plan-review/1",
                            "role": role,
                            "subject_sha256": subject,
                            "plan_sha256": intent.plan.plan_hash,
                            "verdict": review["verdict"],
                            "severity": review["severity"],
                            "unresolved": review["unresolved"],
                            "source_refs": review["evidence_refs"],
                            "producer_run_ref": f"arch007:{run_id}:{role}",
                            "model": trace["provider_receipt"]["model"],
                            "effort": trace["provider_receipt"]["reasoning_effort"],
                            "prompt_version": f"{VERSION}.{role}",
                            "created_at": trace["finished_at"],
                            "expires_at": intent.plan.expires_at.value.isoformat(),
                        },
                    )
            final = call(
                "main_plan",
                {
                    **review_input,
                    "reviews": reviews,
                    "review_refs": refs,
                    "allowed_refs": base["allowed_refs"] + list(refs.values()),
                },
            )
            if final["decision"] != "FULL_PLAN":
                result.update(decision=final["decision"], reason=final["reason"])
                return result
            if not set(refs.values()) <= set(final["evidence_refs"]):
                raise ValueError("MAIN_MISSING_INDEPENDENT_REVIEW_SOURCES")
            for role in ROLES:
                _, current_identity = self.registry.resolve(role, **scope, now=datetime.now(UTC))
                if digest(current_identity) != versions[role]:
                    raise ValueError("FULL_PHASE_PROFILE_CHANGED")
            if monotonic() - started >= 150:
                raise ValueError("FULL_PHASE_DEADLINE")
            if source_valid_until is not None and datetime.now(UTC) >= deadline:
                raise ValueError("RESEARCH_SOURCE_DEADLINE")
            intent = replace(
                intent,
                critic_ref=refs["pre_trade_critic"],
                portfolio_ref=refs["portfolio"],
                risk_analysis_ref=refs["risk"],
                critic_plan_hash=intent.plan.plan_hash,
            )
            result.update(decision="FULL_PLAN", intent=intent.payload(), reason=final["reason"])
        except Exception as error:
            result["reason"] = str(error) or type(error).__name__
        finally:
            result["trace_refs"] = [f"expert-trace:{run_id}:arch007:{role}" for role in sorted(traces)]
        return result
