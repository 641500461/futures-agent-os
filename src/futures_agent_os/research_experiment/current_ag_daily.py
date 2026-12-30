"""Exact forty-bar contract daily research, acquired now; no evaluation or trading.

Only published, granted native daily data are accepted. Dataset authorization is
supplied explicitly by its owner; this module cannot issue a source-use grant or
reuse the historical official-source authority. No tools run during preparation.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import hashlib
from typing import Any, cast
from futures_agent_os.shared_kernel.observability import JsonValue

from futures_agent_os.adapters.tqsdk_research_bars import read_research_bars
from futures_agent_os.reference_market_data import (
    DatasetLayer,
    DatasetManifest,
    DataQualityLevel,
    LicenseTerms,
    PointInTimeRecord,
    QualityReport,
    RevisionInfo,
    SourceProvenance,
    StoredDataset,
    TimeCoverage,
    sha256_digest,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt, SchemaVersion, canonical_json_text, canonical_sha256
from futures_agent_os.research_experiment.mvp_validation import (
    DatasetAuthorizationAuthority,
    ResearchWindowEpisodeIssuer,
)
from futures_agent_os.research_experiment.mvp_replay import replay_market_state_scores
from futures_agent_os.research_experiment.mvp_r_003 import MvpR003ExperimentAdapter
from futures_agent_os.research_experiment.mvp_r_003.contracts import ArtifactRef, ResearchEpisodeInput, SignalOperator
from futures_agent_os.research_experiment.mvp_r_005.treatment_view import build_treatment_metric_view
from futures_agent_os.research_experiment.validation_tools import ValidationConfig
from futures_agent_os.learning_review.arch_learning import normalized


# The legacy AG-named normalizer and artifact namespaces are versioned replay
# identities. Instrument applicability comes from manifest/records, never these labels.
NORMALIZER = "arch008-exact-ag-daily-pit-v1"
CURRENT_POLICY_V1 = "arch008-daily-treatment-stopped-comparisons/v1"
CURRENT_POLICY = "arch008-daily-treatment-stopped-comparisons/v2"
CURRENT_SCOPE = "STOPPED_TREATMENT_COMPARISONS_ONLY_NOT_FREE_TEXT_TRUTH_OR_STRATEGY_QUALIFICATION"
CURRENT_OBSERVATION_CONTRACT = "arch008-current-daily-observation-evidence/1"
CURRENT_CRITERIA: dict[str, Any] = {
    "minimum_evaluated_folds": 2,
    "minimum_oos_signals": 5,
    "stress_cost_multiplier": "2",
    "positive_fold_ratio_minimum": "0.5",
}


def current_code_ref():
    root = Path(__file__).resolve().parents[3]
    paths = (
        "src/futures_agent_os/research_experiment/current_ag_daily.py",
        "src/futures_agent_os/research_experiment/mvp_validation.py",
        "src/futures_agent_os/research_experiment/mvp_r_003/experiment_adapter.py",
        "src/futures_agent_os/research_experiment/mvp_r_005/treatment_view.py",
        "src/futures_agent_os/research_experiment/mvp_replay.py",
        "src/futures_agent_os/research_experiment/validation_tools.py",
    )
    return (
        "current-source-sha256:"
        + hashlib.sha256(b"\n".join(path.encode() + b"\0" + (root / path).read_bytes() for path in paths)).hexdigest()
    )


@dataclass(frozen=True)
class CurrentDailyDataset:
    dataset: StoredDataset
    records: tuple[PointInTimeRecord, ...]
    source_refs: tuple[str, ...]
    source_use_ref: str


def build_current_daily_dataset(
    connection, root: Path, *, instrument: str, as_of: RecordedAt, latest_closed_at: RecordedAt, calendar_ref: str
) -> CurrentDailyDataset:
    """Caller supplies canonical calendar's last-completed-day boundary.

    The latest closed day is a declared dated-calendar fact, not an elapsed-age
    tolerance or the Q4 quote freshness policy. A new calendar policy cannot be
    supplied by model output.
    """
    from futures_agent_os.adapters.tqsdk_instrument_config import sdk_symbol

    source_symbol = sdk_symbol(instrument)
    facts = read_research_bars(
        connection, root, instrument=instrument, as_of=as_of.value, duration_seconds=86400, min_bars=40, max_bars=40
    )
    if facts["research_bar_status"] != "READY" or len(facts["research_bars"]) != 40:
        raise ValueError("NEED_MORE_DATA:EXACT_FORTY_FINAL_DAILY_BARS_REQUIRED")
    if "BACKTEST" not in facts.get("research_bar_permitted_uses", []):
        raise ValueError("NEED_MORE_DATA:EXPLICIT_BACKTEST_USE_REQUIRED")
    bars = facts["research_bars"]
    if (
        not calendar_ref.strip()
        or latest_closed_at.value >= as_of.value
        or RecordedAt.parse(bars[-1]["end"]) != latest_closed_at
    ):
        raise ValueError("NEED_MORE_DATA:LAST_COMPLETED_TRADING_DAY_MISMATCH")
    record_list = []
    for row in bars:
        available = RecordedAt.parse(row["available_at"])
        if any(
            RecordedAt.parse(row[key]).value > as_of.value
            for key in ("available_at", "ingested_at", "published_at", "end")
        ):
            raise ValueError("CURRENT_RESEARCH_FUTURE_PUBLICATION_OR_RECORD")
        values = {
            "instrument_id": instrument,
            "component_contract": instrument,
            "duration_seconds": 86400,
            "trading_date": row["trading_date"],
            "source_ref": row["source_ref"],
            "source_manifest_sha256": row["manifest_sha256"],
            "calendar_ref": calendar_ref,
            "provider_label_ns": row["provider_label_ns"],
            **{key: row[key] for key in ("open", "high", "low", "close", "volume", "open_oi", "close_oi")},
        }
        record_list.append(PointInTimeRecord(RecordedAt.parse(row["end"]), available, values))
    records = tuple(record_list)
    # Canonical bytes are exactly the typed records authorized by the existing
    # dataset authority, not the provider batch JSON silently relabelled.
    content = canonical_json_text(
        tuple(
            {
                "event_time": r.event_time.to_dict()["recorded_at"],
                "available_time": r.available_time.to_dict()["recorded_at"],
                "values": cast(JsonValue, dict(r.values)),
            }
            for r in records
        )
    ).encode()
    source_refs = tuple(sorted(set(row["source_ref"] for row in bars)))
    provenance_ref = canonical_sha256({"sources": source_refs, "calendar": calendar_ref})
    manifest = DatasetManifest(
        EntityId.deterministic("dataset", "current-ag40:" + sha256_digest(content)),
        DatasetLayer.NORMALIZED_PIT,
        "local://arch008/current-ag-daily/" + sha256_digest(content),
        sha256_digest(content),
        NORMALIZER,
        SchemaVersion(1, 0),
        TimeCoverage(records[0].event_time, records[-1].event_time),
        (instrument,),
        SourceProvenance("tqsdk:kline:v1", "tqsdk://kline/" + source_symbol, as_of, None, provenance_ref),
        LicenseTerms(
            "EXPLICIT_TQ_CURRENT_DAILY_SOURCE_USE",
            ",".join(facts["research_bar_permitted_uses"]),
            "GRANT_SCOPED",
            "NO_REDISTRIBUTION",
            "LOCAL_ONLY",
        ),
        as_of,
        as_of,
        QualityReport(
            DataQualityLevel.Q2_RESEARCH,
            "Actual exact-contract daily retrospective research; no execution qualification",
            as_of,
        ),
        RevisionInfo(1, "exact forty currently available native final daily bars", as_of),
        generated_by=NORMALIZER,
        upstream_manifest_ids=tuple(EntityId.parse(ref.removeprefix("research-bar:")) for ref in source_refs),
    )
    return CurrentDailyDataset(StoredDataset(manifest, content), records, source_refs, provenance_ref)


@dataclass(frozen=True)
class CurrentDailyEpisode:
    contract: ResearchEpisodeInput
    view: Any
    window: Any
    records: tuple[PointInTimeRecord, ...]
    stratum: Any
    config: ValidationConfig
    data_authorization: dict[str, Any]
    source_refs: tuple[str, ...]
    advisory_horizon: dict[str, Any] | None
    criterion_policy: str


def current_observation_evidence(episode: CurrentDailyEpisode):
    """Exactly the known forty bars, not withheld labels or experiment outputs."""
    records = episode.records
    if (
        len(records) != 40
        or tuple(sorted(records, key=lambda row: row.event_time.value)) != records
        or len({row.event_time.value for row in records}) != 40
    ):
        raise ValueError("CURRENT_OBSERVATION_EXACT_ORDERED_FORTY_REQUIRED")
    if any(
        row.event_time.value > episode.view.market_cutoff.value
        or row.available_time.value > episode.view.as_of.value
        or row.values.get("instrument_id") != episode.contract.instrument
        or row.values.get("duration_seconds") != 86400
        for row in records
    ):
        raise ValueError("CURRENT_OBSERVATION_FUTURE_OR_SCOPE_MISMATCH")
    columns = ("trading_date", "open", "high", "low", "close", "volume", "open_oi", "close_oi")
    return normalized(
        {
            "contract": CURRENT_OBSERVATION_CONTRACT,
            "columns": columns,
            "rows": tuple(tuple(row.values[key] for key in columns) for row in records),
            "provenance": {
                "instrument": episode.contract.instrument,
                "duration_seconds": 86400,
                "quality": "Q2_RESEARCH",
                "dataset_ref": episode.contract.dataset_ref.to_dict(),
                "source_refs": episode.source_refs,
                "available_as_of": episode.view.as_of.to_dict()["recorded_at"],
                "market_cutoff": episode.view.market_cutoff.to_dict()["recorded_at"],
                "authority_id": episode.data_authorization["authorization_authority_id"],
                "source_use_record_sha256": episode.data_authorization["provider_contract_sha256"],
            },
            "deterministic_regime_scores": tuple(
                (state.value, str(value)) for state, value in replay_market_state_scores(records)
            ),
            "registered_cost_scenario": {
                "ref": episode.contract.cost_ref.to_dict(),
                "round_trip_cost_bps": str(episode.config.round_trip_cost_bps),
                "slippage_bps": str(episode.config.slippage_bps),
                "stress_multipliers": tuple(str(value) for value in episode.config.stress_multipliers),
                "interpretation": "SCENARIO_ASSUMPTIONS_NOT_HISTORICAL_FEE_TRUTH",
            },
            "no_future_or_experiment_results": True,
            "model_holdout_or_forward_evidence": False,
        }
    )


def issue_current_daily_episode(
    source: CurrentDailyDataset,
    *,
    authority: DatasetAuthorizationAuthority,
    provider_contract_sha256: str,
    config: ValidationConfig,
    cost_assumption_ref: str,
    rule_ref: str,
    advisory_horizon: dict[str, Any] | None = None,
    criterion_policy: str = CURRENT_POLICY,
) -> CurrentDailyEpisode:
    if not cost_assumption_ref.strip() or not rule_ref.strip():
        raise ValueError("EXPLICIT_REGISTERED_COST_AND_RULE_REFS_REQUIRED")
    if criterion_policy not in {CURRENT_POLICY, CURRENT_POLICY_V1}:
        raise ValueError("UNSUPPORTED_CURRENT_CRITERION_VERSION")
    if len(source.dataset.manifest.instrument_universe) != 1:
        raise ValueError("EXACT_SINGLE_CONTRACT_DAILY_SOURCE_REQUIRED")
    instrument = source.dataset.manifest.instrument_universe[0]
    ref = authority.authorize(source.dataset, provider_contract_sha256=provider_contract_sha256, records=source.records)
    artifacts = tuple(authority.issue_artifact(ref, instrument, record) for record in source.records)
    view, window = ResearchWindowEpisodeIssuer().issue(
        authority=authority,
        dataset_ref=ref,
        instrument_id=instrument,
        as_of=source.dataset.manifest.as_of,
        artifacts=artifacts,
        config_sha256=config.content_sha256,
    )
    scores = replay_market_state_scores(source.records)
    stratum = max(scores, key=lambda item: (item[1], item[0].value))[0]

    def artifact(kind, uri, content):
        return ArtifactRef(kind, uri, content)

    contract = ResearchEpisodeInput(
        episode_id="current-ag40-" + window.content_sha256,
        instrument=instrument,
        as_of=view.as_of.to_dict()["recorded_at"],
        market_cutoff=view.market_cutoff.to_dict()["recorded_at"],
        acquired_at=view.as_of.to_dict()["recorded_at"],
        dataset_ref=artifact("dataset", "dataset://" + ref.manifest_sha256, ref.manifest_sha256),
        market_snapshot_ref=artifact(
            "market_snapshot", "research-window://" + window.content_sha256, window.content_sha256
        ),
        feature_ref=artifact(
            "feature",
            "regime-score://" + window.content_sha256,
            canonical_sha256(tuple((s.value, str(v)) for s, v in scores)),
        ),
        rule_ref=artifact("rule", rule_ref, canonical_sha256(rule_ref)),
        cost_ref=artifact("cost", cost_assumption_ref, config.content_sha256),
        toolset_ref=artifact("toolset", criterion_policy, canonical_sha256(criterion_policy)),
        signal_operators=(SignalOperator.PRIOR_CLOSE_RETURN_THRESHOLD,),
        allowed_parameter_values=(
            ("direction", ("FOLLOW",) if criterion_policy == CURRENT_POLICY_V1 else ("FOLLOW", "INVERT")),
            ("threshold", (format(config.signal_threshold, "f"),)),
        ),
        market_state=stratum.value,
        warnings=(
            "NON_EVALUATION_RETROSPECTIVE_RESEARCH_ONLY",
            "Registered current cost assumptions are scenario inputs, not historical fee truth",
            "Model-visible window/regime means internal OOS folds are retrospective comparisons, not untouched model holdout or forward evidence",
        ),
        unknowns=("future regime persistence", "current strategy edge", "forward qualification"),
        evidence_refs=(),
        tradable=False,
        future_result_present=False,
    )
    return CurrentDailyEpisode(
        contract,
        view,
        window,
        source.records,
        stratum,
        config,
        ref.to_dict(),
        source.source_refs,
        advisory_horizon,
        criterion_policy,
    )


def prepare_current_plan(episode: CurrentDailyEpisode, hypothesis, *, code_ref: str):
    horizon = episode.advisory_horizon
    if (
        not horizon
        or RecordedAt.parse(horizon["last_completed_close"]) != episode.view.market_cutoff
        or RecordedAt.parse(horizon["target_close"]).value <= episode.view.as_of.value
    ):
        raise ValueError("CANONICAL_CURRENT_ADVISORY_HORIZON_REQUIRED")
    if (
        dict(hypothesis.parameters).get("direction") not in dict(episode.contract.allowed_parameter_values)["direction"]
        or hypothesis.primary_metric != "signal_accuracy"
        or hypothesis.market_condition != episode.contract.market_state
    ):
        raise ValueError("CURRENT_DECLARED_COMPILER_POLICY_MISMATCH")
    expected_family = (
        "MOMENTUM_CONTINUATION" if dict(hypothesis.parameters)["direction"] == "FOLLOW" else "MEAN_REVERSION"
    )
    if hypothesis.family.value != expected_family:
        raise ValueError("CURRENT_HYPOTHESIS_FAMILY_DIRECTION_MISMATCH")
    if Decimal("2") not in episode.config.stress_multipliers:
        raise ValueError("CURRENT_POLICY_REQUIRES_DECLARED_DOUBLE_COST_STRESS")
    plan = MvpR003ExperimentAdapter().instantiate(episode.contract, hypothesis, episode.config, code_ref=code_ref)
    return {
        "criterion_policy": episode.criterion_policy,
        "criterion_parameters": dict(CURRENT_CRITERIA),
        "research_episode_input": episode.contract.to_dict(),
        "data_authorization": episode.data_authorization,
        "source_refs": episode.source_refs,
        "advisory_horizon": dict(horizon),
        "verdict_scope": CURRENT_SCOPE,
        "hypothesis": hypothesis.to_dict(),
        "plan": plan.to_dict(),
        "data_scope": "EXACT_CONTRACT40_D1_Q2_ACQUIRED_NOW_RETROSPECTIVE_NON_EVALUATION",
        "strategy_qualification": False,
        "tradable": False,
        "promotion_allowed": False,
    }


def run_current_plan(episode: CurrentDailyEpisode, hypothesis, frozen, *, result_authority):
    # No caller in this task invokes this method on actual data before review.
    from futures_agent_os.research_experiment.mvp_r_003 import ExecutableExperimentPlan

    plan = ExecutableExperimentPlan.hydrate(frozen["plan"])
    expected = normalized(prepare_current_plan(episode, hypothesis, code_ref=plan.code_ref))
    if {key: frozen.get(key) for key in expected} != expected:
        raise ValueError("CURRENT_FROZEN_DESIGN_OR_POLICY_CHANGED")
    if plan.code_ref.startswith("current-source-sha256:") and plan.code_ref != current_code_ref():
        raise ValueError("CURRENT_POLICY_SOURCE_VERSION_CHANGED")
    packet = MvpR003ExperimentAdapter().execute_replay(
        plan=plan,
        episode=episode.view,
        window=episode.window,
        records=episode.records,
        market_state=episode.stratum,
        config=episode.config,
        result_authority=result_authority,
        hypothesis=hypothesis,
    )
    view = build_treatment_metric_view(packet, hypothesis=hypothesis, plan=plan, config=episode.config)
    decision = stopped_policy_decision(view, episode.config)
    return {
        "raw_packet": packet.to_dict(),
        "treatment_metric_view": view.to_dict(),
        "criterion_policy": episode.criterion_policy,
        "verdict_scope": CURRENT_SCOPE,
        **decision,
        "strategy_qualification": False,
        "tradable": False,
        "promotion_allowed": False,
    }


def stopped_policy_decision(view, config):
    """Every comparison uses the same retained OOS folds and signal counts."""
    metrics = view.metric_map
    populated = [i for i in range(1, view.fold_count + 1) if int(metrics.get(f"fold_{i}_signal_count", "0")) > 0]
    count = sum(int(metrics[f"fold_{i}_signal_count"]) for i in populated)
    if (
        view.fold_count < CURRENT_CRITERIA["minimum_evaluated_folds"]
        or len(populated) < 2
        or count < CURRENT_CRITERIA["minimum_oos_signals"]
    ):
        return {
            "policy_verdict": "NEED_MORE_DATA",
            "reason": "INSUFFICIENT_RETAINED_OOS_FOLDS_OR_SIGNALS",
            "evaluated_folds": view.fold_count,
            "oos_signal_count": count,
        }

    def accuracy(name):
        return (
            sum(Decimal(metrics[f"fold_{i}_{name}"]) * int(metrics[f"fold_{i}_signal_count"]) for i in populated)
            / count
        )

    extra = (config.round_trip_cost_bps + config.slippage_bps) / Decimal(10000) * count
    treated = sum(Decimal(metrics[f"fold_{i}_proxy_net_return"]) for i in populated) - extra
    control = sum(Decimal(metrics[f"fold_{i}_counterfactual_net_return"]) for i in populated) - extra
    follow_accuracy, control_accuracy = accuracy("signal_accuracy"), accuracy("counterfactual_signal_accuracy")
    positive = Decimal(sum(Decimal(metrics[f"fold_{i}_proxy_net_return"]) > 0 for i in populated)) / len(populated)
    supported = follow_accuracy > control_accuracy and treated > control and positive >= Decimal("0.5")
    return {
        "policy_verdict": "ACCEPT" if supported else "REJECT",
        "evaluated_folds": view.fold_count,
        "oos_signal_count": count,
        "stopped_oos_metrics": {
            "signal_accuracy": str(follow_accuracy),
            "control_signal_accuracy": str(control_accuracy),
            "stressed_net_return": str(treated),
            "control_stressed_net_return": str(control),
            "positive_fold_ratio": str(positive),
        },
    }
