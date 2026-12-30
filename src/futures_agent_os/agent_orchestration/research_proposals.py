"""Read-only, bounded projection of preregistered non-authoritative research.

The catalog is supplied explicitly; this module generates no hypothesis, issues
no data grant, executes no experiment and activates no strategy.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from copy import deepcopy
from typing import Any

from sqlalchemy import text

from futures_agent_os.learning_review.arch_learning import digest, normalized, validate_freeze
from futures_agent_os.learning_review.grok_candidate_validation import hydrate_experiment
from futures_agent_os.research_experiment.mvp_r_003 import HypothesisSpec
from futures_agent_os.research_experiment.mvp_r_003.contracts import ResearchEpisodeInput, ValidationStatus
from futures_agent_os.research_experiment.mvp_r_003.hypothesis_validator import HypothesisValidator


CRITERION_POLICY = "mvp-r003-relative-comparisons/v1"


def validate_proposal(entry):
    """Validate exact binding and executable language, never scientific truth."""
    frozen = entry["prepared"]
    binding = entry["research_binding"]
    registration = entry["registration"]
    from futures_agent_os.research_experiment.current_ag_daily import (
        CURRENT_POLICY,
        CURRENT_POLICY_V1,
        CURRENT_SCOPE,
        CURRENT_CRITERIA,
    )

    policy = registration.get("criterion_policy")
    current_policy = policy in {CURRENT_POLICY, CURRENT_POLICY_V1}
    expected_scope = (
        CURRENT_SCOPE if current_policy else "REGISTERED_RELATIVE_COMPARISONS_NOT_FREE_TEXT_HYPOTHESIS_TRUTH"
    )
    if frozen["binding"] != binding or frozen["registration"] != registration:
        raise ValueError("RESEARCH_PROPOSAL_BINDING_MISMATCH")
    if (
        policy not in {CRITERION_POLICY, CURRENT_POLICY, CURRENT_POLICY_V1}
        or frozen.get("criterion_policy") != policy
        or frozen.get("verdict_scope") != expected_scope
        or registration.get("explicit_hypothesis") != frozen["hypothesis"]
        or registration["strategy_ref"] != binding["strategy_ref"]
        or registration["strategy_version"] != binding["strategy_version"]
        or registration["horizon"] != binding["horizon"]
        or registration["instrument"] != binding["scope"]["instrument"]
        or registration["decision_scope"] != binding["scope"]["decision_scope"]
    ):
        raise ValueError("RESEARCH_PROPOSAL_REGISTRATION_MISMATCH")
    validate_freeze(frozen, {"strategy_ref": binding["strategy_ref"], "instrument": binding["scope"]["instrument"]})
    hypothesis = HypothesisSpec.hydrate(frozen["hypothesis"])
    allowed = ("FOLLOW", "INVERT") if policy == CURRENT_POLICY else ("FOLLOW",)
    if dict(hypothesis.parameters).get("direction") not in allowed:
        raise ValueError("RESEARCH_PROPOSAL_POLICY_SUPPORTS_FOLLOW_ONLY")
    if current_policy and (
        frozen.get("criterion_parameters") != CURRENT_CRITERIA or not frozen.get("advisory_horizon")
    ):
        raise ValueError("CURRENT_FROZEN_CRITERIA_AND_HORIZON_REQUIRED")
    episode = ResearchEpisodeInput.hydrate(frozen["research_episode_input"])
    if (
        binding["horizon"] != "daily-close"
        or hypothesis.market_condition != episode.market_state
        or hypothesis.primary_metric != "signal_accuracy"
        or HypothesisValidator().validate(episode, hypothesis).status is not ValidationStatus.EXECUTABLE
        or frozen["plan"]["config_ref"] != "validation-config://" + frozen["validation_config"]
        or registration["research_episode_id"] != episode.episode_id
    ):
        raise ValueError("RESEARCH_PROPOSAL_NOT_EXECUTABLE")


def proposal_semantic_key(entry):
    """Identity of the actual test, independent of prose/IDs/evidence wording."""
    validate_proposal(entry)
    frozen = entry["prepared"]
    hypothesis = frozen["hypothesis"]
    episode = frozen["research_episode_input"]
    plan = frozen["plan"]
    return digest(
        {
            "signal": {
                key: hypothesis[key]
                for key in ("family", "market_condition", "signal_operator", "parameters", "primary_metric", "control")
            },
            "horizon": frozen["binding"]["horizon"],
            "market_cutoff": episode["market_cutoff"],
            "research_instrument": episode["instrument"],
            "criterion_policy": frozen["criterion_policy"],
            "plan": {
                key: plan[key]
                for key in (
                    "dataset_ref",
                    "window",
                    "train_bars",
                    "test_bars",
                    "step_bars",
                    "embargo_bars",
                    "tool_requests",
                    "primary_metric",
                    "control",
                    "stop_rule",
                    "config_ref",
                    "code_ref",
                )
            },
        }
    )


def publish_proposal(connection, *, account_id, entry):
    """Append an immutable native proposal; caller commits after preparation."""
    entry = normalized(entry)
    validate_proposal(entry)
    prepared_at = datetime.fromisoformat(entry["prepared_at"])
    expires_at = datetime.fromisoformat(entry["expires_at"])
    now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    if prepared_at.tzinfo is None or expires_at.tzinfo is None or not prepared_at <= now < expires_at:
        raise ValueError("RESEARCH_PROPOSAL_TIME_BOUNDARY")
    if not entry.get("native_receipt", {}).get("response_id"):
        raise ValueError("RESEARCH_PROPOSAL_NATIVE_RECEIPT_REQUIRED")
    content_hash = digest(entry)
    semantic_hash = proposal_semantic_key(entry)
    rejected = connection.execute(
        text("""SELECT 1 FROM agent_shadow.research_proposal_experiment
        WHERE account_id=:account AND decision_scope=:scope AND strategy_ref=:strategy
        AND semantic_sha256=:semantic AND verdict='REJECT' LIMIT 1"""),
        {
            "account": account_id,
            "semantic": semantic_hash,
            "scope": entry["research_binding"]["scope"]["decision_scope"],
            "strategy": entry["research_binding"]["strategy_ref"],
        },
    ).scalar_one_or_none()
    if rejected is not None:
        raise ValueError("KNOWN_REJECTED_RESEARCH_PROPOSAL_NOT_DECISION_ELIGIBLE")
    proposal_ref = "research-proposal://" + content_hash
    binding = entry["research_binding"]
    connection.execute(
        text("""INSERT INTO agent_shadow.research_proposal
        (account_id,decision_scope,strategy_ref,instrument,proposal_ref,content_sha256,semantic_sha256,content,prepared_at,expires_at)
        VALUES (:account,:scope,:strategy,:instrument,:ref,:hash,:semantic,CAST(:content AS jsonb),:prepared,:expires)
        ON CONFLICT DO NOTHING"""),
        {
            "account": account_id,
            "scope": binding["scope"]["decision_scope"],
            "strategy": binding["strategy_ref"],
            "instrument": binding["scope"]["instrument"],
            "ref": proposal_ref,
            "hash": content_hash,
            "semantic": semantic_hash,
            "content": json.dumps(entry),
            "prepared": prepared_at,
            "expires": expires_at,
        },
    )
    existing = (
        connection.execute(
            text(
                "SELECT content_sha256,content FROM agent_shadow.research_proposal WHERE account_id=:account AND proposal_ref=:ref"
            ),
            {"account": account_id, "ref": proposal_ref},
        )
        .mappings()
        .one_or_none()
    )
    if existing is None:
        raise ValueError("RESEARCH_PROPOSAL_SEMANTIC_DUPLICATE")
    if existing["content_sha256"] != content_hash or existing["content"] != entry:
        raise ValueError("RESEARCH_PROPOSAL_IDEMPOTENCY_CONFLICT")
    return proposal_ref


def publish_proposal_experiment(connection, *, account_id, entry, payload):
    """Append scoped research evidence without inventing a closed trade."""
    entry, payload = normalized(entry), normalized(payload)
    validate_proposal(entry)
    _, _, packet, verdict = hydrate_experiment(payload)
    frozen = entry["prepared"]
    if (
        payload["hypothesis"] != frozen["hypothesis"]
        or payload["plan"] != frozen["plan"]
        or payload["dataset_manifest_sha256"] != frozen["dataset_manifest_sha256"]
        or payload.get("criterion_policy") != frozen["criterion_policy"]
        or payload.get("verdict_scope") != frozen["verdict_scope"]
        or not packet.complete
    ):
        raise ValueError("RESEARCH_RESULT_DIFFERS_FROM_ORIGINAL_FROZEN_PROPOSAL")
    binding = entry["research_binding"]
    experiment_ref = "research-experiment://" + payload["content_sha256"]
    connection.execute(
        text("""INSERT INTO agent_shadow.research_proposal_experiment
        (account_id,decision_scope,strategy_ref,instrument,proposal_ref,experiment_ref,semantic_sha256,binding,payload,verdict)
        VALUES (:account,:scope,:strategy,:instrument,:proposal,:experiment,:semantic,CAST(:binding AS jsonb),CAST(:payload AS jsonb),:verdict)
        ON CONFLICT (account_id,experiment_ref) DO NOTHING"""),
        {
            "account": account_id,
            "scope": binding["scope"]["decision_scope"],
            "strategy": binding["strategy_ref"],
            "instrument": binding["scope"]["instrument"],
            "proposal": "research-proposal://" + digest(entry),
            "experiment": experiment_ref,
            "semantic": proposal_semantic_key(entry),
            "binding": json.dumps(binding),
            "payload": json.dumps(payload),
            "verdict": verdict.verdict.value,
        },
    )
    return experiment_ref


RESEARCH_EVIDENCE_MAX_BYTES = 32768


def experiment_research_evidence(payload, experiment_ref):
    """Project exact registered measurements, never infer trading qualification.

    Retain the entire treatment metric view, including actual fold manifest and
    units, separately from the stopped-policy comparison. Raw tool packets stay
    source-bound rather than duplicated. Oversized evidence is explicitly absent
    and cannot support a candidate; no prefix of folds is presented as complete.
    """
    binding = {
        "experiment_ref": experiment_ref,
        "source_path": "agent_shadow.research_proposal_experiment.payload",
        "sha256": digest(payload),
        "content_sha256": payload.get("content_sha256"),
    }
    evidence: dict[str, Any] = {
        "schema": "arch008.experiment-research-evidence/1",
        "status": "COMPLETE",
        "authority": "RESEARCH_MEASUREMENTS_ONLY_NO_CURRENT_EDGE_OR_EXECUTION_AUTHORITY",
        "full_payload_binding": binding,
    }
    for key in (
        "criterion_policy",
        "verdict_scope",
        "mode",
        "tradable",
        "promotion_allowed",
        "market_cutoff",
        "record_count",
        "stopped_policy_metrics",
    ):
        if key in payload:
            evidence[key] = deepcopy(payload[key])
    if "treatment_metric_view" in payload:
        # Its own schema labels the raw treatment and control; do not conflate
        # full-window results with the registered retained-fold comparison.
        evidence["raw_treatment_metric_view"] = deepcopy(payload["treatment_metric_view"])
    if "validation_config_value" in payload:
        evidence["validation_config"] = deepcopy(payload["validation_config_value"])
    if "stop_rule" in payload.get("plan", {}):
        evidence["stop_rule"] = payload["plan"]["stop_rule"]
    packet = payload.get("result", {})
    if packet:
        evidence["tool_statuses"] = [
            {key: deepcopy(item[key]) for key in ("tool", "status", "warnings", "source_refs") if key in item}
            for item in packet.get("tool_runs", [])
        ]
        for key in ("complete", "evaluator_future_data_present", "limitations"):
            if key in packet:
                evidence[key] = deepcopy(packet[key])
    if (
        len(json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode())
        > RESEARCH_EVIDENCE_MAX_BYTES
    ):
        return {
            "schema": evidence["schema"],
            "status": "INCOMPLETE",
            "reason": "RESEARCH_EVIDENCE_BYTE_BOUND",
            "authority": evidence["authority"],
            "full_payload_binding": binding,
            "verdict_scope": payload.get("verdict_scope"),
        }
    return evidence


class ResearchProposalProjection:
    def __init__(self, *, account_id: str, strategy_ref: str, maximum_entries: int = 20):
        if not 1 <= maximum_entries <= 100:
            raise ValueError("research proposal limit must be 1..100")
        self.account_id, self.strategy_ref, self.maximum_entries = account_id, strategy_ref, maximum_entries

    def __call__(self, connection, event, cutoff):
        if connection.execute(text("SELECT to_regclass('agent_shadow.research_proposal')")).scalar_one() is None:
            return {"research_proposals": [], "research_proposal_status": "NEED_MORE_DATA:CATALOG_NOT_INSTALLED"}
        rows = (
            connection.execute(
                text("""SELECT proposal_ref,content,published_at FROM agent_shadow.research_proposal
            WHERE account_id=:account AND decision_scope=:scope AND strategy_ref=:strategy
            AND instrument=:instrument AND prepared_at<=:cutoff AND published_at<=:cutoff AND expires_at>:cutoff
            ORDER BY published_at DESC,proposal_ref DESC LIMIT :limit"""),
                {
                    "account": self.account_id,
                    "scope": event.decision_scope,
                    "strategy": self.strategy_ref,
                    "instrument": event.instrument,
                    "cutoff": cutoff,
                    "limit": self.maximum_entries + 1,
                },
            )
            .mappings()
            .all()
        )
        experiments = (
            connection.execute(
                text("""SELECT experiment_ref,binding,verdict,payload,recorded_at,semantic_sha256
            FROM agent_shadow.research_proposal_experiment WHERE account_id=:account AND decision_scope=:scope
            AND strategy_ref=:strategy AND instrument=:instrument AND recorded_at<=:cutoff
            ORDER BY recorded_at DESC,experiment_ref DESC LIMIT 100"""),
                {
                    "account": self.account_id,
                    "scope": event.decision_scope,
                    "strategy": self.strategy_ref,
                    "instrument": event.instrument,
                    "cutoff": cutoff,
                },
            )
            .mappings()
            .all()
        )
        if len(rows) > self.maximum_entries:
            return {"research_proposals": [], "research_proposal_status": "NEED_MORE_DATA:CATALOG_SELECTION_LIMIT"}
        selected = []
        for row in rows:
            entry = row["content"]
            try:
                validate_proposal(entry)
            except ValueError, TypeError, KeyError:
                return {"research_proposals": [], "research_proposal_status": "NEED_MORE_DATA:INVALID_CATALOG"}
            selected.append(
                {**entry, "proposal_ref": row["proposal_ref"], "published_at": row["published_at"].isoformat()}
            )
        # Recent history is bounded, but an applicable rejection never ages
        # out merely because unrelated newer experiments filled that limit.
        experiments = list(experiments)
        known_refs = {item["experiment_ref"] for item in experiments}
        for entry in selected:
            rejection = (
                connection.execute(
                    text("""SELECT experiment_ref,binding,verdict,payload,recorded_at,semantic_sha256
                FROM agent_shadow.research_proposal_experiment WHERE account_id=:account AND decision_scope=:scope
                AND strategy_ref=:strategy AND instrument=:instrument AND semantic_sha256=:semantic
                AND verdict='REJECT' AND recorded_at<=:cutoff ORDER BY recorded_at DESC LIMIT 1"""),
                    {
                        "account": self.account_id,
                        "scope": event.decision_scope,
                        "strategy": self.strategy_ref,
                        "instrument": event.instrument,
                        "semantic": proposal_semantic_key(entry),
                        "cutoff": cutoff,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if rejection is not None and rejection["experiment_ref"] not in known_refs:
                experiments.append(rejection)
                known_refs.add(rejection["experiment_ref"])
        experiment_inputs = [
            {
                "experiment_ref": row["experiment_ref"],
                "binding": row["binding"],
                "verdict": row["verdict"],
                "semantic_key": row["semantic_sha256"],
                "criterion_policy": row["payload"]["criterion_policy"],
                "verdict_scope": row["payload"]["verdict_scope"],
                "recorded_at": row["recorded_at"].isoformat(),
                "activation_allowed": False,
                "source_kind": "STANDALONE_RESEARCH_EXPERIMENT_NOT_CLOSED_TRADE_LEARNING",
                "research_evidence": experiment_research_evidence(row["payload"], row["experiment_ref"]),
            }
            for row in experiments
        ]
        return {
            "research_proposals": selected,
            "research_experiment_results": experiment_inputs,
            "research_proposal_status": "AVAILABLE" if selected else "NEED_MORE_DATA",
            "research_proposal_authority": "PROPOSAL_ONLY_NO_ACTIVATION_OR_CURRENT_EDGE_CLAIM",
        }


def candidate_research_gaps(snapshot, binding, *, data_contract=None):
    """Proposal generation stays free; executable candidates need exact support.

    This gate is installed only when the new catalog is part of the snapshot.
    A retrospective daily plan cannot be supported by minute-bar availability.
    """
    if data_contract is not None and data_contract.binding == binding and data_contract.horizon != "daily-close":
        # Intraday data contracts are not the daily frozen-proposal catalog.
        # Their own exact bound experiments and data are independently checked
        # by StrategyDataRegistry in both graph and full phase.
        return []
    if "research_proposals" not in snapshot:
        return []
    if any(
        item["binding"] == binding and item["verdict"] == "REJECT"
        for item in snapshot.get("research_experiment_results", [])
    ):
        return ["NEED_MORE_DATA:EXACT_RESEARCH_HYPOTHESIS_REJECTED"]
    if any(
        item["binding"] == binding and item.get("research_evidence", {}).get("status") == "INCOMPLETE"
        for item in snapshot.get("research_experiment_results", [])
    ):
        return ["NEED_MORE_DATA:EXPERIMENT_EVIDENCE_INCOMPLETE"]
    matches = [entry for entry in snapshot["research_proposals"] if entry["research_binding"] == binding]
    if len(matches) != 1:
        return ["NEED_MORE_DATA:EXACT_PREREGISTERED_PROPOSAL_REQUIRED"]
    try:
        validate_proposal(matches[0])
    except ValueError, TypeError, KeyError:
        return ["NEED_MORE_DATA:INVALID_PREREGISTERED_PROPOSAL"]
    if any(
        item.get("semantic_key") == proposal_semantic_key(matches[0]) and item["verdict"] == "REJECT"
        for item in snapshot.get("research_experiment_results", [])
    ):
        return ["NEED_MORE_DATA:SEMANTIC_RESEARCH_HYPOTHESIS_REJECTED"]
    coverage = snapshot.get("research_bar_coverage", {})
    if (
        snapshot.get("research_bar_status") != "READY"
        or coverage.get("duration_seconds") != 86400
        or coverage.get("instrument") != binding["scope"]["instrument"]
        or any(
            snapshot.get("research_fields", {}).get(field, {}).get("duration_seconds") != 86400
            for field in ("ohlcv", "volume", "open_interest")
        )
    ):
        return ["NEED_MORE_DATA:DAILY_CLOSE_REQUIRES_EXACT_DAILY_RESEARCH_FIELDS"]
    if (
        snapshot.get("research_bar_decision_eligible") is not True
        or "SIMULATION_DECISION" not in snapshot.get("research_bar_permitted_uses", [])
        or any(
            snapshot.get("research_fields", {}).get(field, {}).get("decision_eligible") is not True
            for field in ("ohlcv", "volume", "open_interest")
        )
    ):
        return ["NEED_MORE_DATA:RESEARCH_BAR_SIMULATION_DECISION_USE_REQUIRED"]
    return []


class InstalledResearchProjection:
    """One RR snapshot for proposal choices and separately licensed trade bars."""

    def __init__(
        self,
        *,
        account_id,
        strategy_ref,
        bar_config=None,
        proposals_enabled=True,
        instrument=None,
        decision_scope=None,
    ):
        self.proposals = (
            ResearchProposalProjection(account_id=account_id, strategy_ref=strategy_ref) if proposals_enabled else None
        )
        self.bar_config = bar_config
        self.instrument, self.decision_scope = instrument, decision_scope
        self.series = None
        self.multiframe = False
        if bar_config is not None and "series" in bar_config:
            series = bar_config["series"]
            self.multiframe = bar_config.get("selection_scope") == "EVENT_PHASE_AND_DAILY"
            if (
                not isinstance(series, list)
                or not 1 <= len(series) <= 3
                or (not self.multiframe and bar_config.get("selection_scope") != "EVENT_PHASE")
                or any(
                    not isinstance(item, dict)
                    or set(item) != {"duration_seconds", "min_bars", "max_bars"}
                    or type(item["duration_seconds"]) is not int
                    or not (
                        60 <= item["duration_seconds"] <= 3600 or self.multiframe and item["duration_seconds"] == 86400
                    )
                    or item["duration_seconds"] % 60
                    or type(item["min_bars"]) is not int
                    or type(item["max_bars"]) is not int
                    or not 2 <= item["min_bars"] <= item["max_bars"] <= 80
                    for item in series
                )
                or len({item["duration_seconds"] for item in series}) != len(series)
                or sum(item["max_bars"] for item in series) > 120
                or bar_config.get("primary_duration_seconds") not in {item["duration_seconds"] for item in series}
                or any(key in bar_config for key in ("duration_seconds", "min_bars", "max_bars"))
            ):
                raise ValueError("BOUNDED_PHASE_SCOPED_BAR_SERIES_CONFIG_REQUIRED")
            if self.multiframe and (
                bar_config["primary_duration_seconds"] != 60
                or {v["duration_seconds"]: v["min_bars"] for v in series} != {60: 30, 86400: 12}
            ):
                raise ValueError("FINAL_MINUTE_AND_NATIVE_DAILY_SERIES_REQUIRED")
            self.series = tuple(dict(item) for item in series)

    def __call__(self, connection, event, cutoff):
        if (
            self.instrument is not None
            and event.instrument != self.instrument
            or self.decision_scope is not None
            and event.decision_scope != self.decision_scope
        ):
            raise ValueError("EXACT_CONFIGURED_RESEARCH_PROJECTION_SCOPE_REQUIRED")
        result = {} if self.proposals is None else self.proposals(connection, event, cutoff)
        if self.bar_config is None:
            return result
        if self.series is None:
            result.update(self._bars(connection, event, cutoff, self.bar_config))
            return result
        # The event carries the separately validated dated-calendar occurrence.
        # A native trading day can span multiple phases including a prior evening.
        # Use the same read-only transaction and publication cutoff for both.
        series = {
            str(config["duration_seconds"]): self._bars(
                connection,
                event,
                cutoff,
                config,
                phase=None
                if config["duration_seconds"] == 86400
                else {"phase_start": event.phase_start, "phase_end": event.phase_end},
            )
            for config in self.series
        }
        primary = str(self.bar_config["primary_duration_seconds"])
        if self.multiframe and series[primary]["research_bar_status"] == "READY":
            minute = series[primary]["research_fields"]["ohlcv"]
            rows = minute["value"]
            minute.update(
                complete=True,
                sample_times=[bar["end"] for bar in rows],
                latest_at=rows[-1]["end"],
                trading_day=rows[-1]["trading_date"],
                session_id=rows[-1]["session"],
            )
        result.update(series[primary])
        result["research_bar_series"] = series
        result["research_bar_primary_duration_seconds"] = int(primary)
        return result

    def _bars(self, connection, event, cutoff, config, *, phase=None):
        from futures_agent_os.adapters.tqsdk_research_bars import read_research_bars

        bars = read_research_bars(
            connection,
            Path(self.bar_config["root"]),
            instrument=event.instrument,
            as_of=cutoff,
            duration_seconds=config["duration_seconds"],
            min_bars=config["min_bars"],
            max_bars=config["max_bars"],
            **(phase or {}),
        )
        result = {**bars, "research_fields": {}}
        if bars["research_bar_status"] != "READY":
            return result
        records = bars["research_bars"]
        common = {
            "purpose": "RESEARCH",
            "licensed": True,
            "is_trade_data": True,
            "source_ref": records[-1]["source_ref"],
            "source_refs": bars["research_bar_source_refs"],
            "available_at": max(record["available_at"] for record in records),
            "duration_seconds": config["duration_seconds"],
            "instrument": event.instrument,
            "quality_level": "Q2_RESEARCH",
            "execution_authority": False,
            "permitted_uses": bars.get("research_bar_permitted_uses", []),
            "decision_eligible": bars.get("research_bar_decision_eligible") is True
            and "SIMULATION_DECISION" in bars.get("research_bar_permitted_uses", []),
        }
        result["research_fields"] = {
            "ohlcv": {**common, "value": records},
            "volume": {**common, "value": [record["volume"] for record in records], "semantics": "PER_BAR_TRADED_LOTS"},
            "open_interest": {
                **common,
                "value": [record["close_oi"] for record in records],
                "semantics": "BAR_CLOSE_OPEN_INTEREST_LOTS",
            },
        }
        return result
