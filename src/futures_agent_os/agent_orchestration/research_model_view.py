"""Lossless source binding with a compact, non-authoritative research model view.

The full snapshot remains the deterministic validator/journal input. This view
only removes repeated bar encodings and bulky prepared/tool envelopes from the
model request; owner facts, quotes, learning inputs and every scoped result remain.
No selection limit, time filtering, current-time lookup or quality promotion occurs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
import hashlib
import json
from typing import Any

BAR_COLUMNS = ("trading_date", "open", "high", "low", "close", "volume", "open_oi", "close_oi")
TEN_SIMULATION_POLICY_SCOPE = "TEN_CONTRACT_LOCAL_SIMULATION_ONLY"


def uses_direct_strategy(snapshot: Mapping[str, Any], policy: Mapping[str, Any]) -> bool:
    return (
        policy.get("scope") == TEN_SIMULATION_POLICY_SCOPE
        and snapshot.get("decision_scope") == "main-lh-i-simulation"
        and snapshot.get("instrument") in policy.get("direct_strategy_instruments", ())
    )


def simulation_model_summary(
    snapshot: Mapping[str, Any], *, full_snapshot_ref: str, bar_review: bool = False
) -> dict[str, Any]:
    """Expose local derived statistics and accounting rules without forwarding quote rows."""
    from .simulation_review_facts import DIRECT_INSTRUMENTS, simulation_review_facts
    from .simulation_window_evidence import simulation_window_evidence

    view = {
        key: snapshot[key]
        for key in (
            "instrument",
            "account_id",
            "decision_scope",
            "snapshot_at",
            "phase_start",
            "phase_end",
            "session",
            "trading_date",
        )
        if key in snapshot
    }
    view.update(
        full_snapshot_ref=full_snapshot_ref,
        execution_authority=False,
        quote_data_semantics=(
            "Aggregate local observations from minute book samples, not traded bars or fill prices. "
            "Price region is deliberately rounded and used only to form a proposed entry band. "
            "The owner rechecks the actual book, limit, risk and protection before an order."
        ),
    )
    for key, fields in (
        ("portfolio_facts", ("cash", "equity", "realized_pnl")),
        ("risk_facts", ("risk_status", "available_risk", "reserved_risk")),
    ):
        facts = snapshot.get(key, {})
        if isinstance(facts, Mapping):
            view[key] = {field: facts[field] for field in fields if field in facts}
    book = snapshot.get("quote_records", [])
    window = snapshot.get("research_quote_window", {})
    if bar_review and isinstance(window, Mapping) and isinstance(window.get("records"), list):
        # Direction comes from completed trade bars. Only the current
        # executable book participates in the simulation price checks.
        window = {**window, "records": window["records"][-1:]}
        snapshot = {**snapshot, "research_quote_window": window}
    governed = snapshot.get("proposal_reference_inputs", {}).get("governed_simulation", {})
    economics = governed.get("rule_binding", {}).get("parameters", {})
    try:
        tick = Decimal(economics["tick_size"])
        latest = book[0]
        bid, ask, bid_depth, ask_depth = (
            Decimal(latest[key]) for key in ("bid_price", "ask_price", "bid_size", "ask_size")
        )
        if tick <= 0 or not 0 < bid <= ask or min(bid_depth, ask_depth) <= 0:
            raise ValueError("invalid quote")
        levels = [(Decimal(row["bid_price"]) + Decimal(row["ask_price"])) / 2 for row in window.get("records", [])]
        mid = (bid + ask) / 2
        block = tick * 10
        floor = (mid / block).to_integral_value(rounding=ROUND_FLOOR) * block
        book_bias = (bid_depth - ask_depth) / (bid_depth + ask_depth)
        view["local_market_summary"] = {
            "reference_price_region": [str(floor), str(floor + block)],
            "sample_count": len(levels),
            "midpoint_change_ticks": str(((levels[-1] - levels[0]) / tick).quantize(Decimal(1))) if levels else None,
            "midpoint_range_ticks": str(((max(levels) - min(levels)) / tick).quantize(Decimal(1))) if levels else None,
            "current_spread_ticks": str((ask - bid) / tick),
            "current_book_bias": "BUY_HEAVY"
            if book_bias >= Decimal(".2")
            else "SELL_HEAVY"
            if book_bias <= Decimal("-.2")
            else "BALANCED",
        }
    except ArithmeticError, IndexError, KeyError, TypeError, ValueError, InvalidOperation:
        view["local_market_summary"] = {"status": "AGGREGATE_UNAVAILABLE"}
    view["simulation_economics"] = {
        key: economics[key]
        for key in ("fees", "tick_size", "multiplier", "margin_long_rate", "margin_short_rate")
        if key in economics
    }
    # The scan and full-plan paths share this view. Bind the same derived
    # evidence to every role without changing the source or its data gates.
    if bar_review:
        view["quote_data_semantics"] = (
            "One current quote for execution checks. The rule uses closed 1m, 5m, 15m, daily and weekly bars. Review the fixed proposal. Never infer an entry "
            "from the rounded region. The owner rechecks the current book, risk and protection."
        )
    if (snapshot.get("instrument") in DIRECT_INSTRUMENTS or bar_review) and snapshot.get(
        "decision_scope"
    ) == "main-lh-i-simulation":
        if not bar_review:
            view["window_evidence"] = simulation_window_evidence(snapshot)
        view["review_facts"] = simulation_review_facts(snapshot, include_pair=bar_review)
    return view


NATIVE_KEYS = frozenset(
    {"research_bars", "research_proposals", "research_experiment_results", "research_bar_status", "research_bar_series"}
)
BULKY_KEYS = frozenset(
    {"prepared", "payload", "tool_results", "tool_receipts", "native_receipt", "registration", "research_episode_input"}
)
PLAN_KEYS = (
    "hypothesis_ref",
    "dataset_ref",
    "window",
    "train_bars",
    "test_bars",
    "step_bars",
    "embargo_bars",
    "primary_metric",
    "control",
    "stop_rule",
    "config_ref",
    "code_ref",
)
SUMMARY_KEYS = (
    "verdict",
    "assessment",
    "summary",
    "reason",
    "reasons",
    "findings",
    "warnings",
    "unresolved",
    "criterion_policy",
    "criterion_parameters",
    "verdict_scope",
    "binding",
    "research_binding",
    "semantic_key",
    "semantic_sha256",
    "scope",
    "expires_at",
    "valid_until",
    "effective_until",
    "proposal_expires_at",
    "applicability",
    "negative_evidence",
    "counter_evidence",
    "counter_evidence_refs",
    "rejection_reasons",
    "required_evidence",
    "horizon",
    "advisory_horizon",
    "hypothesis",
    "plan",
    "content_sha256",
    "dataset_manifest_sha256",
)


def _digest(value: object) -> str:
    # Same byte convention as arch_shadow.digest for valid JSON source snapshots.
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _reference(full_ref: str, path: str, value: object) -> dict[str, str]:
    return {"full_snapshot_ref": full_ref, "source_path": path, "sha256": _digest(value)}


def _compact_result(value: Mapping[str, Any], *, full_ref: str, path: str) -> dict[str, Any]:
    """Keep all applicability/negative summaries, replacing only bulky envelopes."""
    result = {key: deepcopy(item) for key, item in value.items() if key not in BULKY_KEYS}
    references = {}
    for key in BULKY_KEYS & value.keys():
        original = value[key]
        references[key] = _reference(full_ref, path + "." + key, original)
        if isinstance(original, Mapping):
            summary = {name: deepcopy(original[name]) for name in SUMMARY_KEYS if name in original}
            # Plans may contain tool requests/raw windows. Bind them fully but
            # expose only the registered criteria/horizon and scalar plan refs.
            if isinstance(summary.get("plan"), Mapping):
                summary["plan"] = {
                    name: deepcopy(summary["plan"][name]) for name in PLAN_KEYS if name in summary["plan"]
                }
            if summary:
                result[key + "_summary"] = summary
    if references:
        result["full_source_envelopes"] = references
    return result


def _compact_proposal(entry: Mapping[str, Any], *, full_ref: str, path: str) -> dict[str, Any]:
    result = _compact_result(entry, full_ref=full_ref, path=path)
    prepared = entry.get("prepared", {})
    if not isinstance(prepared, Mapping):
        raise ValueError("RESEARCH_MODEL_VIEW_PREPARED_SHAPE")
    # Full binding is never reduced: exact hypothesis, strategy/version, scope
    # and horizon must still be visible for learned/research rejection matching.
    if "research_binding" in entry:
        result["research_binding"] = deepcopy(entry["research_binding"])
    result["hypothesis"] = deepcopy(prepared.get("hypothesis"))
    result["criterion"] = {
        key: deepcopy(prepared[key])
        for key in ("criterion_policy", "criterion_parameters", "verdict_scope")
        if key in prepared
    }
    result["prepared_constraints"] = {
        key: deepcopy(prepared[key])
        for key in (
            "advisory_horizon",
            "data_scope",
            "strategy_qualification",
            "tradable",
            "promotion_allowed",
            "activation_allowed",
            "execution_authority",
            "qualification_scope",
            "scope",
            "expires_at",
        )
        if key in prepared
    }
    plan = prepared.get("plan", {})
    if isinstance(plan, Mapping):
        result["registered_plan"] = {key: deepcopy(plan[key]) for key in PLAN_KEYS if key in plan}
        result["registered_plan_ref"] = _reference(full_ref, path + ".prepared.plan", plan)
    registration = entry.get("registration", {})
    if isinstance(registration, Mapping):
        # Current episode/manifest references and explicit advisory expiration
        # remain, without replaying signed authorization or raw tool payloads.
        result["registration_refs"] = {
            key: deepcopy(registration[key])
            for key in (
                "research_episode_id",
                "dataset_ref",
                "dataset_manifest_sha256",
                "source_ref",
                "source_refs",
                "criterion_policy",
                "criterion_parameters",
                "verdict_scope",
                "horizon",
                "advisory_horizon",
                "current_advisory_horizon",
                "expires_at",
                "strategy_ref",
                "strategy_version",
                "instrument",
                "decision_scope",
            )
            if key in registration
        }
    # The generic envelope summary would duplicate hypothesis/plan here.
    result.pop("prepared_summary", None)
    return result


def _bar_provenance(
    bars: Sequence[Mapping[str, Any]],
    *,
    full_ref: str,
    source_path: str = "research_bars",
    columns: Sequence[str] = BAR_COLUMNS,
) -> dict[str, Any]:
    """Display shared/PIT metadata, bind operational row detail to full source.

    The eight observations remain visible for every row. Per-row exchange label,
    session/calendar identity and timestamp vectors stay in the original full
    snapshot rather than consuming the model budget. Varying actual availability,
    publication, source/use/quality facts stay explicit; no PIT fact is inferred.
    """
    common: dict[str, Any] = {}
    varying: dict[str, Any] = {}
    aliases: dict[str, str] = {}
    source_bound_keys = []
    visible_varying = {
        "available_at",
        "ingested_at",
        "published_at",
        "source_ref",
        "manifest_sha256",
        "purpose",
        "quality_level",
        "permitted_uses",
        "decision_eligible",
        "execution_authority",
    }
    for key in sorted(set().union(*(set(row) for row in bars)) - set(columns)):
        values = [deepcopy(row.get(key)) for row in bars]
        if values and all(value == values[0] for value in values):
            common[key] = values[0]
        elif key in visible_varying:
            identical = next((name for name, prior in varying.items() if prior == values), None)
            if identical is None:
                varying[key] = values
            else:
                aliases[key] = identical
        else:
            source_bound_keys.append(key)
    result = {"common_row_metadata": common, "row_metadata_vectors": varying, "row_metadata_aliases": aliases}
    if source_bound_keys:
        result["source_bound_row_metadata"] = {
            **_reference(full_ref, source_path, list(bars)),
            "keys": source_bound_keys,
            "row_order": "Same index as bar_table.rows; original full source retained unchanged",
        }
    return result


def _factor_field_metadata(metadata: Mapping[str, Mapping[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Shared permission/quality/PIT declarations once; exact per-field overrides."""
    names = list(metadata)
    common = {}
    if names:
        for key, value in metadata[names[0]].items():
            if all(key in metadata[name] and metadata[name][key] == value for name in names):
                common[key] = deepcopy(value)
    specific = {
        name: {key: deepcopy(value) for key, value in values.items() if key not in common}
        for name, values in metadata.items()
    }
    return common, specific


def _compact_repeated_review_research(view: dict[str, Any], *, full_ref: str) -> dict[str, Any]:
    """Intern identical later-research envelopes; every review fact remains.

    This is a lossless input encoding, not a review selection or summary. The
    original immutable snapshot remains the deterministic validation input.
    """
    entries = view.get("trade_review_inputs", [])
    if not isinstance(entries, list):
        return view
    counts: dict[str, int] = {}
    originals: dict[str, Any] = {}
    paths: dict[str, list[str]] = {}
    for index, entry in enumerate(entries):
        facts = entry.get("facts") if isinstance(entry, Mapping) else None
        if not isinstance(facts, Mapping) or not isinstance(facts.get("later_research"), Mapping):
            continue
        original = facts["later_research"]
        key = _digest(original)
        counts[key] = counts.get(key, 0) + 1
        originals[key] = original
        paths.setdefault(key, []).append(f"trade_review_inputs[{index}].facts.later_research")
    repeated = [key for key, count in counts.items() if count > 1]
    if not repeated:
        return view
    if "trade_review_research_reference_table" in view:
        raise ValueError("TRADE_REVIEW_RESEARCH_REFERENCE_TABLE_ALREADY_PRESENT")
    indices = {key: index for index, key in enumerate(repeated)}
    for entry in entries:
        facts = entry.get("facts") if isinstance(entry, Mapping) else None
        if isinstance(facts, dict) and isinstance(facts.get("later_research"), Mapping):
            key = _digest(facts["later_research"])
            if key in indices:
                facts["later_research"] = {"review_research_ref_index": indices[key]}
    view["trade_review_research_reference_table"] = {
        "schema_version": "arch008-review-research-reference-view/1",
        "full_snapshot_ref": full_ref,
        "values": [deepcopy(originals[key]) for key in repeated],
        "source_bindings": [{"sha256": key, "source_paths": paths[key]} for key in repeated],
        "encoding": "Each facts.later_research={review_research_ref_index:n} expands to values[n] exactly; every review, result, hypothesis, source and counter-evidence remains available here once",
    }
    return view


def research_model_view(
    snapshot: Mapping[str, Any], *, full_snapshot_ref: str | None = None, _source_path: str = ""
) -> dict[str, Any]:
    """Compact new native research only; never mutate/select/truncate source facts."""
    view = deepcopy(dict(snapshot))
    if not NATIVE_KEYS.intersection(snapshot):
        return view
    full_hash = _digest(dict(snapshot))
    full_ref = full_snapshot_ref or "snapshot-sha256:" + full_hash
    view["model_view_binding"] = {
        "schema_version": "arch008-research-model-view/2",
        "full_snapshot_sha256": full_hash,
        "full_snapshot_ref": full_ref,
        "authority": "MODEL_INPUT_ONLY_NOT_DOMAIN_OR_EXECUTION_AUTHORITY",
        "deterministic_validation_input": "UNCHANGED_ORIGINAL_SNAPSHOT",
    }
    bars = snapshot.get("research_bars", [])
    if not isinstance(bars, (list, tuple)) or any(not isinstance(row, Mapping) for row in bars):
        raise ValueError("RESEARCH_MODEL_VIEW_BAR_SHAPE")
    fields = snapshot.get("research_fields", {})
    if not isinstance(fields, Mapping):
        raise ValueError("RESEARCH_MODEL_VIEW_FIELD_SHAPE")
    bar_columns = ("start", "end", *BAR_COLUMNS) if "research_bar_series" in snapshot or _source_path else BAR_COLUMNS
    if bar_columns != BAR_COLUMNS and any(
        not isinstance(row.get(key), str) or not row[key] for row in bars for key in ("start", "end")
    ):
        raise ValueError("RESEARCH_MODEL_VIEW_ROW_TIME_REQUIRED")
    bar_path = (_source_path + "." if _source_path else "") + "research_bars"
    provenance = _bar_provenance(bars, full_ref=full_ref, source_path=bar_path, columns=bar_columns)
    provenance["source_snapshot_path"] = bar_path
    provenance["row_count"] = len(bars)
    # Keep every source label and use restriction; moving them does not certify
    # a new quality level or turn a research-use grant into execution authority.
    for key in tuple(view):
        if key.startswith("research_bar_") and key != "research_bar_series":
            provenance[key] = view.pop(key)
    metadata = {}
    field_views = deepcopy(dict(fields))
    expected = {
        "ohlcv": list(bars),
        "volume": [row.get("volume") for row in bars],
        "open_interest": [row.get("close_oi") for row in bars],
    }
    for field, value in expected.items():
        if field not in fields:
            continue
        original = fields[field]
        if not isinstance(original, Mapping):
            raise ValueError("RESEARCH_MODEL_VIEW_FIELD_SHAPE")
        actual = original.get("value")
        if not isinstance(actual, (list, tuple)) or list(actual) != value:
            raise ValueError("RESEARCH_MODEL_VIEW_INCONSISTENT_REPEATED_VALUES")
        metadata[field] = {key: deepcopy(item) for key, item in original.items() if key != "value"}
        field_views[field] = {
            "value_ref": "research_data.bar_table",
            "metadata_ref": "research_data.provenance.field_metadata." + field,
            "columns": list(bar_columns) if field == "ohlcv" else ["volume" if field == "volume" else "close_oi"],
        }
    common_metadata, per_field_metadata = _factor_field_metadata(metadata)
    provenance["field_metadata_common"] = common_metadata
    provenance["field_metadata"] = per_field_metadata
    provenance["field_metadata_encoding"] = "Exact metadata = field_metadata_common merged with field_metadata[field]"
    view.pop("research_bars", None)
    view["research_fields"] = field_views
    view["research_data"] = {
        "bar_table": {
            "columns": list(bar_columns),
            "rows": [[deepcopy(row.get(key)) for key in bar_columns] for row in bars],
        },
        "provenance": provenance,
    }
    if "research_bar_series" in snapshot:
        series = snapshot["research_bar_series"]
        if not isinstance(series, Mapping) or not series:
            raise ValueError("RESEARCH_MODEL_VIEW_BAR_SERIES_SHAPE")
        primary = str(snapshot.get("research_bar_primary_duration_seconds"))
        if primary not in series:
            raise ValueError("RESEARCH_MODEL_VIEW_PRIMARY_BAR_SERIES_REQUIRED")
        primary_bundle = series[primary]
        if not isinstance(primary_bundle, Mapping) or any(
            snapshot.get(key) != value for key, value in primary_bundle.items()
        ):
            raise ValueError("RESEARCH_MODEL_VIEW_PRIMARY_BAR_SERIES_MISMATCH")
        compact_series = {}
        for duration, bundle in series.items():
            if not isinstance(duration, str) or not isinstance(bundle, Mapping):
                raise ValueError("RESEARCH_MODEL_VIEW_BAR_SERIES_SHAPE")
            path = (_source_path + "." if _source_path else "") + "research_bar_series." + duration
            if duration == primary:
                compact_series[duration] = {
                    "primary_view_ref": "research_data",
                    "research_fields_ref": "research_fields",
                    **_reference(full_ref, path, dict(bundle)),
                }
            else:
                compact_series[duration] = research_model_view(bundle, full_snapshot_ref=full_ref, _source_path=path)
        view["research_bar_series"] = compact_series
    # These root labels describe only consumed Q4 quotes, never the separate
    # Q2 bars. Place them beside that explicit scope instead of contradicting
    # actual traded volume/OI or implying that the new table is Q4.
    quote_semantics = deepcopy(view.get("quote_data_semantics", {}))
    for key in ("source", "quality_level", "is_trade_bar", "has_volume_or_open_interest"):
        if key in view:
            quote_semantics[key] = view.pop(key)
    quote_semantics["applies_to"] = "quote_records only; research_data has its own source quality and permissions"
    view["quote_data_semantics"] = quote_semantics
    if "research_proposals" in snapshot:
        view["research_proposals"] = [
            _compact_proposal(entry, full_ref=full_ref, path=f"research_proposals[{i}]")
            for i, entry in enumerate(snapshot["research_proposals"])
        ]
    if "research_experiment_results" in snapshot:
        view["research_experiment_results"] = [
            _compact_result(entry, full_ref=full_ref, path=f"research_experiment_results[{i}]")
            for i, entry in enumerate(snapshot["research_experiment_results"])
        ]
    if "research_bar_series" in snapshot:
        view = _compact_repeated_review_research(view, full_ref=full_ref)
    return view


def compact_model_fan_in(value: Mapping[str, Any]) -> dict[str, Any]:
    """Intern repeated complete ArtifactRefs only in the synthesis model input.

    Original domain/journal fan-in stays unchanged. Every claim and applicability
    fact remains in place; dictionary references expand to the exact original
    objects, including their timestamps and source hashes.
    """
    fields = {"artifact_id", "artifact_kind", "schema_version", "content_hash", "as_of", "created_at"}
    counts: dict[str, int] = {}
    originals: dict[str, dict[str, Any]] = {}

    def visit(item: Any) -> None:
        if isinstance(item, Mapping):
            if set(item) == fields:
                key = _digest(dict(item))
                counts[key] = counts.get(key, 0) + 1
                originals[key] = deepcopy(dict(item))
            else:
                for child in item.values():
                    visit(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child)

    visit(value)
    repeated = [key for key in counts if counts[key] > 1]
    if not repeated:
        return deepcopy(dict(value))
    if "model_view_reference_table" in value:
        raise ValueError("FAN_IN_MODEL_REFERENCE_TABLE_ALREADY_PRESENT")
    indices = {key: index for index, key in enumerate(repeated)}

    def compact(item: Any) -> Any:
        if isinstance(item, Mapping):
            if set(item) == fields and _digest(dict(item)) in indices:
                return {"artifact_ref_index": indices[_digest(dict(item))]}
            return {key: compact(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [compact(child) for child in item]
        return deepcopy(item)

    result = compact(value)
    result["model_view_reference_table"] = {
        "schema_version": "arch008-synthesis-reference-view/1",
        "full_fan_in_sha256": _digest(dict(value)),
        "artifact_refs": [originals[key] for key in repeated],
        "encoding": "Each {artifact_ref_index:n} expands to artifact_refs[n]; exact original fan_in retained",
    }
    return result
