"""Compact model requests bind full source facts without rewriting domain truth."""

from copy import deepcopy
import hashlib
import json

import pytest

from futures_agent_os.agent_orchestration.research_model_view import BAR_COLUMNS, research_model_view


def snapshot():
    bars = [
        {
            "trading_date": f"closed-day-{index:02}",
            "open": str(100 + index),
            "high": str(103 + index),
            "low": str(99 + index),
            "close": str(102 + index),
            "volume": str(10 + index),
            "open_oi": str(200 + index),
            "close_oi": str(201 + index),
            "id": index,
            "start": f"actual-start-{index}",
            "phase_start": f"actual-start-{index}",
            "end": f"actual-end-{index}",
            "phase_end": f"actual-end-{index}",
            "calendar_revision_ref": f"calendar:{index}",
            "source_ref": "research-bar:one-native-batch",
            "manifest_sha256": "fixture-manifest",
            "available_at": "2026-11-05T00:06:37+08:00",
            "ingested_at": "2026-11-05T00:06:38+08:00",
            "published_at": "2026-11-05T01:00:00+08:00",
        }
        for index in range(40)
    ]
    common = {
        "purpose": "RESEARCH",
        "licensed": True,
        "is_trade_data": True,
        "quality_level": "Q2_RESEARCH",
        "instrument": "SHFE.AG2612",
        "duration_seconds": 86400,
        "permitted_uses": ["RESEARCH", "BACKTEST", "SIMULATION_DECISION"],
        "decision_eligible": True,
        "execution_authority": False,
        "source_ref": "research-bar:one-native-batch",
    }
    binding = {
        "hypothesis_ref": "hypothesis:native-1",
        "strategy_ref": "grok-bot-discretionary-v1",
        "strategy_version": "grok-bot-discretionary-v1",
        "horizon": "daily-close",
        "scope": {"instrument": "SHFE.AG2612", "decision_scope": "prod-ag2612-simulation"},
    }
    proposal = {
        "proposal_ref": "research-proposal:native-1",
        "research_binding": binding,
        "prepared_at": "2026-11-05T01:01:00+08:00",
        "published_at": "2026-11-05T01:02:00+08:00",
        "expires_at": "2026-11-05T15:00:00+08:00",
        "prepared": {
            "hypothesis": {
                "expected_observable": "follow registered signal",
                "falsification_condition": "fails frozen relative criterion",
                "parameters": {"direction": "FOLLOW"},
                "strongest_counter_evidence_refs": ["counter:known-1"],
            },
            "binding": binding,
            "criterion_policy": "registered-current-relative-v2",
            "criterion_parameters": {"accuracy": ">control"},
            "verdict_scope": "RELATIVE_RESEARCH_ONLY",
            "plan": {
                "dataset_ref": "dataset:current40",
                "window": {"start": "closed-day-00", "end": "closed-day-39"},
                "train_bars": 20,
                "test_bars": 5,
                "embargo_bars": 1,
                "step_bars": 5,
                "tool_requests": [{"input": {"duplicate_bars": deepcopy(bars)}} for _ in range(5)],
            },
            "research_episode_input": {"raw_observations": deepcopy(bars)},
        },
        "registration": {
            "research_episode_id": "episode:current40",
            "horizon": "daily-close",
            "advisory_horizon": {"target_close": "2026-11-05T15:00:00+08:00"},
            "signed_authorization": {"proof": "full-hidden-registration"},
        },
        "native_receipt": {"response_id": "response:actual-native", "raw_messages": ["hidden-native-response"]},
    }
    negatives = [
        {
            "experiment_ref": f"research-experiment:negative-{index}",
            "binding": deepcopy(binding),
            "semantic_key": f"semantic-{index}",
            "verdict": "REJECT",
            "scope": deepcopy(binding["scope"]),
            "expires_at": "2026-11-05T15:00:00+08:00",
            "recorded_at": f"negative-recorded-{index}",
            "criterion_policy": "registered-current-relative-v2",
            "verdict_scope": "RELATIVE_RESEARCH_ONLY",
            "activation_allowed": False,
            "reason": f"known negative reason {index}",
            "payload": {
                "binding": deepcopy(binding),
                "scope": deepcopy(binding["scope"]),
                "proposal_expires_at": "2026-11-05T15:00:00+08:00",
                "negative_evidence": [f"counter:{index}"],
                "tool_results": [{"huge_raw_trial": list(range(50))} for _ in range(5)],
            },
        }
        for index in range(121)
    ]
    return {
        "source": "consumed_q4_bid_ask_marks",
        "quality_level": "Q4_EXECUTION",
        "is_trade_bar": False,
        "has_volume_or_open_interest": False,
        "purpose": "RESEARCH",
        "execution_authority": False,
        "quote_records": [
            {
                "snapshot_id": "market_snapshot:exact-q4",
                "bid_price": "15000",
                "ask_price": "15001",
                "as_of": "quote-cutoff",
            }
        ],
        "portfolio_facts": {
            "cash": "999872.61775",
            "positions": [{"position_id": "p1", "quantity": "1", "stop": "14000", "version": 3}],
        },
        "risk_facts": {
            "reserved_risk": "37",
            "available_risk": "963",
            "current_intent_health": "NOT_EVALUATED",
            "last_admission_evaluation": {"stored_health_permit": False, "recorded_at": "prior-real-admission"},
        },
        "source_read_snapshot": {
            "isolation": "REPEATABLE_READ_READ_ONLY",
            "cutoff": "same-rr-cutoff",
            "mvcc_snapshot": "same-mvcc",
        },
        "learning_inputs": [
            {
                "binding": deepcopy(binding),
                "verdict": "REJECT",
                "consumed_source_refs": ["closed-episode:original"],
                "result": {"full_payload_not_to_truncate": list(range(150))},
            }
        ],
        "learning_input_selection": {
            "total": 101,
            "selected": 100,
            "omitted_count": 1,
            "limitations": ["applicable old rejection may be omitted"],
        },
        "research_bars": bars,
        "research_bar_status": "READY",
        "research_bar_quality": "Q2_RESEARCH",
        "research_bar_permitted_uses": ["RESEARCH", "BACKTEST", "SIMULATION_DECISION"],
        "research_bar_decision_eligible": True,
        "research_bar_execution_authority": False,
        "research_bar_coverage": {
            "count": 40,
            "required": 40,
            "duration_seconds": 86400,
            "cutoff": "same-rr-cutoff",
            "corrections": [],
        },
        "research_fields": {
            "ohlcv": {**common, "value": deepcopy(bars)},
            "volume": {**common, "semantics": "PER_BAR_TRADED_LOTS", "value": [row["volume"] for row in bars]},
            "open_interest": {
                **common,
                "semantics": "BAR_CLOSE_OPEN_INTEREST_LOTS",
                "value": [row["close_oi"] for row in bars],
            },
            "news": {"purpose": "RESEARCH", "value": {"full_original_headline": "unchanged"}},
        },
        "research_proposals": [proposal],
        "research_experiment_results": negatives,
    }


def test_one_exact40_daily_table_replaces_repeated_values_and_bulky_prepared():
    source = snapshot()
    view = research_model_view(source, full_snapshot_ref="artifact:full-original")
    table = view["research_data"]["bar_table"]
    assert table["columns"] == list(BAR_COLUMNS)
    assert table["rows"] == [[row[key] for key in BAR_COLUMNS] for row in source["research_bars"]]
    assert len(table["rows"]) == 40 and len(table["rows"][0]) == 8
    assert "research_bars" not in view
    assert all("value" not in view["research_fields"][field] for field in ("ohlcv", "volume", "open_interest"))
    assert "prepared" not in view["research_proposals"][0]
    assert "tool_requests" not in view["research_proposals"][0]["registered_plan"]
    encoded = json.dumps(view)
    assert (
        "duplicate_bars" not in encoded and "huge_raw_trial" not in encoded and "hidden-native-response" not in encoded
    )
    assert view["research_fields"]["news"] == source["research_fields"]["news"]


def test_full_source_and_view_are_independently_mutable_copies():
    source = snapshot()
    before = deepcopy(source)
    view = research_model_view(source)
    assert source == before
    view["portfolio_facts"]["positions"][0]["quantity"] = "999"
    view["learning_inputs"][0]["result"]["full_payload_not_to_truncate"].append("view-only")
    view["research_data"]["bar_table"]["rows"][0][1] = "0"
    assert source == before


def test_owner_quote_learning_and_rr_boundary_are_complete_and_unchanged():
    source = snapshot()
    view = research_model_view(source)
    for key in [
        "portfolio_facts",
        "risk_facts",
        "quote_records",
        "learning_inputs",
        "learning_input_selection",
        "source_read_snapshot",
    ]:
        assert view[key] == source[key]
    assert len(view["learning_inputs"][0]["result"]["full_payload_not_to_truncate"]) == 150
    assert view["research_proposals"][0]["research_binding"] == source["research_proposals"][0]["research_binding"]
    assert (
        view["research_proposals"][0]["expires_at"] == "2026-11-05T15:00:00+08:00"
    )  # expired facts are retained, not made current
    assert (
        view["research_proposals"][0]["registration_refs"]["advisory_horizon"]
        == source["research_proposals"][0]["registration"]["advisory_horizon"]
    )


def test_every_known_negative_including_scope_expiry_and_counter_evidence_is_retained():
    source = snapshot()
    view = research_model_view(source)
    assert len(view["research_experiment_results"]) == 121
    for original, compact in zip(source["research_experiment_results"], view["research_experiment_results"]):
        for key in [
            "experiment_ref",
            "binding",
            "semantic_key",
            "verdict",
            "scope",
            "expires_at",
            "reason",
            "criterion_policy",
            "verdict_scope",
            "activation_allowed",
        ]:
            assert compact[key] == original[key]
        assert compact["payload_summary"]["proposal_expires_at"] == original["payload"]["proposal_expires_at"]
        assert compact["payload_summary"]["negative_evidence"] == original["payload"]["negative_evidence"]
        assert compact["full_source_envelopes"]["payload"]["source_path"].endswith(".payload")


def test_full_snapshot_hash_matches_original_and_changes_when_hidden_prepared_changes():
    source = snapshot()
    view = research_model_view(source, full_snapshot_ref="artifact:actual-snapshot")
    expected = hashlib.sha256(
        json.dumps(source, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    ).hexdigest()
    assert view["model_view_binding"]["full_snapshot_sha256"] == expected
    assert view["model_view_binding"]["full_snapshot_ref"] == "artifact:actual-snapshot"
    assert view["model_view_binding"]["authority"] == "MODEL_INPUT_ONLY_NOT_DOMAIN_OR_EXECUTION_AUTHORITY"
    assert view["model_view_binding"]["deterministic_validation_input"] == "UNCHANGED_ORIGINAL_SNAPSHOT"
    changed = deepcopy(source)
    changed["research_proposals"][0]["prepared"]["research_episode_input"]["hidden_change"] = (
        "only fullsource sees this"
    )
    other = research_model_view(changed, full_snapshot_ref="artifact:actual-snapshot")
    assert other["research_data"] == view["research_data"]
    assert other["model_view_binding"]["full_snapshot_sha256"] != expected
    assert (
        other["research_proposals"][0]["full_source_envelopes"]["prepared"]["sha256"]
        != view["research_proposals"][0]["full_source_envelopes"]["prepared"]["sha256"]
    )


def test_quote_q4_and_actual_research_q2_remain_explicitly_separate():
    source = snapshot()
    view = research_model_view(source)
    assert "quality_level" not in view and "is_trade_bar" not in view and "has_volume_or_open_interest" not in view
    assert view["quote_data_semantics"]["quality_level"] == "Q4_EXECUTION"
    assert (
        view["quote_data_semantics"]["is_trade_bar"] is False
        and view["quote_data_semantics"]["has_volume_or_open_interest"] is False
    )
    provenance = view["research_data"]["provenance"]
    assert provenance["research_bar_quality"] == "Q2_RESEARCH"
    assert provenance["research_bar_execution_authority"] is False and view["execution_authority"] is False
    assert all(
        {**provenance["field_metadata_common"], **metadata}["quality_level"] == "Q2_RESEARCH"
        and {**provenance["field_metadata_common"], **metadata}["execution_authority"] is False
        for metadata in provenance["field_metadata"].values()
    )
    assert "Q4_EXECUTION" not in json.dumps(view["research_data"])


def test_legacy_input_semantics_are_unchanged_and_not_aliased():
    source = {
        "quote_records": [{"source": "legacy"}],
        "is_trade_bar": False,
        "quality_level": "Q4_EXECUTION",
        "research_fields": {"ohlcv": {"value": ["legacy-field-shape"]}},
    }
    view = research_model_view(source)
    assert view == source and "model_view_binding" not in view
    view["quote_records"][0]["source"] = "changed"
    assert source["quote_records"][0]["source"] == "legacy"


@pytest.mark.parametrize("field,wrong", [("volume", None), ("open_interest", ["incorrect"]), ("ohlcv", [])])
def test_inconsistent_repeated_values_cannot_be_hidden_by_compaction(field, wrong):
    source = snapshot()
    source["research_fields"][field]["value"] = wrong
    with pytest.raises(ValueError, match="INCONSISTENT"):
        research_model_view(source)


def test_source_bound_operational_metadata_and_visible_pit_reconstruct_original_values():
    source = snapshot()
    view = research_model_view(source, full_snapshot_ref="artifact:original-full")
    p = view["research_data"]["provenance"]
    reference = p["source_bound_row_metadata"]
    assert reference["full_snapshot_ref"] == "artifact:original-full"
    assert reference["source_path"] == "research_bars"
    assert (
        reference["sha256"]
        == hashlib.sha256(
            json.dumps(source["research_bars"], sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    for index, row in enumerate(source["research_bars"]):
        for key, value in row.items():
            if key in BAR_COLUMNS:
                continue
            if key in p["common_row_metadata"]:
                actual = p["common_row_metadata"][key]
            elif key in reference["keys"]:
                actual = source[reference["source_path"]][index][key]
            else:
                actual = p["row_metadata_vectors"][p["row_metadata_aliases"].get(key, key)][index]
            assert actual == value
    assert {"start", "phase_start", "end", "phase_end", "calendar_revision_ref", "id"} <= set(reference["keys"])
    assert p["common_row_metadata"]["available_at"] == source["research_bars"][0]["available_at"]


def test_field_metadata_is_factored_once_and_reconstructs_every_permission_and_semantic():
    source = snapshot()
    view = research_model_view(source)
    p = view["research_data"]["provenance"]
    for field in ("ohlcv", "volume", "open_interest"):
        assert {**p["field_metadata_common"], **p["field_metadata"][field]} == {
            key: value for key, value in source["research_fields"][field].items() if key != "value"
        }
    assert p["field_metadata_common"]["licensed"] is True
    assert p["field_metadata_common"]["decision_eligible"] is True
    assert p["field_metadata"]["volume"]["semantics"] == "PER_BAR_TRADED_LOTS"
    assert p["field_metadata"]["open_interest"]["semantics"] == "BAR_CLOSE_OPEN_INTEREST_LOTS"


def test_varying_actual_availability_remains_visible_and_hidden_identity_changes_full_binding():
    source = snapshot()
    source["research_bars"][1]["available_at"] = "2026-11-05T00:07:00+08:00"
    source["research_fields"]["ohlcv"]["value"] = deepcopy(source["research_bars"])
    view = research_model_view(source)
    assert view["research_data"]["provenance"]["row_metadata_vectors"]["available_at"][1] == "2026-11-05T00:07:00+08:00"
    changed = deepcopy(source)
    changed["research_bars"][0]["calendar_revision_ref"] = "different-retained-calendar-identity"
    changed["research_fields"]["ohlcv"]["value"] = deepcopy(changed["research_bars"])
    other = research_model_view(changed)
    assert view["research_data"]["bar_table"] == other["research_data"]["bar_table"]
    assert view["model_view_binding"]["full_snapshot_sha256"] != other["model_view_binding"]["full_snapshot_sha256"]
    assert (
        view["research_data"]["provenance"]["source_bound_row_metadata"]["sha256"]
        != other["research_data"]["provenance"]["source_bound_row_metadata"]["sha256"]
    )


def test_current_prepared_horizon_and_nonpromotion_constraints_are_visible_when_registration_has_only_nominal_horizon():
    source = snapshot()
    entry = source["research_proposals"][0]
    entry["registration"] = {
        "horizon": "daily-close",
        "current_stage_path": "private-stage-ref",
        "current_stage_sha256": "source-stage-hash",
    }
    constraints = {
        "advisory_horizon": {
            "last_completed_close": "2026-11-04T15:00:00+08:00",
            "target_close": "2026-11-05T15:00:00+08:00",
            "target_trading_date": "2026-11-05",
        },
        "data_scope": "EXACT_AG40_D1_Q2_ACQUIRED_NOW_RETROSPECTIVE_NON_EVALUATION",
        "strategy_qualification": "NOT_VALIDATED",
        "tradable": False,
        "promotion_allowed": False,
    }
    entry["prepared"].update(deepcopy(constraints))
    view = research_model_view(source)
    assert view["research_proposals"][0]["prepared_constraints"] == constraints
    assert view["research_proposals"][0]["registration_refs"]["horizon"] == "daily-close"
    assert "prepared" not in view["research_proposals"][0]


def test_real_shaped_calendar_identity_vectors_do_not_repeat_in_model_input_and_all121_negatives_remain():
    from datetime import datetime, UTC, timedelta
    from futures_agent_os.shared_kernel import EntityId

    source = snapshot()
    for i, row in enumerate(source["research_bars"]):
        end = datetime(2026, 9, 2, 7, tzinfo=UTC) + timedelta(days=i)
        row.update(
            calendar_revision_ref=str(
                EntityId.deterministic("trading_calendar_revision", "synthetic-calendar-" + str(i))
            ),
            end=end.isoformat(),
            phase_end=end.isoformat(),
            start=(end - timedelta(hours=18)).isoformat(),
            phase_start=(end - timedelta(hours=18)).isoformat(),
            expected_next_start=(end + timedelta(hours=6)).isoformat(),
            datetime=str(1790000000000000000 + i * 86400000000000),
            provider_label_ns=str(1790000000000000000 + i * 86400000000000),
        )
    source["research_fields"]["ohlcv"]["value"] = deepcopy(source["research_bars"])
    before = deepcopy(source)
    view = research_model_view(source, full_snapshot_ref="artifact:synthetic-full")
    p = view["research_data"]["provenance"]
    assert not p["row_metadata_vectors"]
    assert all(row["calendar_revision_ref"] not in json.dumps(view) for row in source["research_bars"])
    assert len(view["research_data"]["bar_table"]["rows"]) == 40
    assert len(view["research_experiment_results"]) == 121
    for key in (
        "portfolio_facts",
        "risk_facts",
        "quote_records",
        "learning_inputs",
        "learning_input_selection",
        "source_read_snapshot",
    ):
        assert view[key] == source[key]
    assert source == before


def test_opt_in_actual_failed_contexts_reduce_source_metadata_without_changing_domain_facts():
    import os
    from pathlib import Path

    fixture = os.environ.get("FAO_ARCH008_MODEL_VIEW_CAPTURE")
    if not fixture:
        pytest.skip("Explicit retained private actual input fixture required")
    records = json.loads(Path(fixture).read_text())
    assert len(records) == 3
    for record in records:
        full = record["snapshot"]
        prior = record["trace"]["input"]
        original = deepcopy(full)
        view = research_model_view(full, full_snapshot_ref=prior["source_ref"])
        compact = {**prior, "snapshot": view}

        def encoded(value):
            return json.dumps(value, sort_keys=True, separators=(",", ":"))

        assert len(encoded(compact)) < 15500
        assert len(encoded(prior)) - len(encoded(compact)) > 7800
        assert len(encoded(view["research_data"])) < 6200
        for key in (
            "portfolio_facts",
            "risk_facts",
            "quote_records",
            "learning_inputs",
            "learning_input_selection",
            "source_read_snapshot",
        ):
            assert view[key] == full[key]
        assert view["research_data"]["bar_table"]["rows"] == [
            [row.get(key) for key in BAR_COLUMNS] for row in full["research_bars"]
        ]
        assert view["model_view_binding"]["schema_version"].endswith("/2")
        assert full == original


def expand_model_fan_in(value):
    """Test oracle: follow the explicit dictionary references, with no filtering."""
    compact = deepcopy(value)
    table = compact.pop("model_view_reference_table", None)
    if table is None:
        return compact

    def expand(item):
        if isinstance(item, dict):
            if set(item) == {"artifact_ref_index"}:
                return deepcopy(table["artifact_refs"][item["artifact_ref_index"]])
            return {key: expand(child) for key, child in item.items()}
        if isinstance(item, list):
            return [expand(child) for child in item]
        return item

    return expand(compact)


def test_synthesis_reference_dictionary_roundtrip_preserves_every_claim_scope_conflict_and_counterref():
    from futures_agent_os.agent_orchestration.research_model_view import compact_model_fan_in

    ref = {
        "artifact_id": {"namespace": "artifact", "value": "fixture-source"},
        "artifact_kind": "market_snapshot",
        "content_hash": "sha256:" + "a" * 64,
        "schema_version": {"major": 1, "minor": 0},
        "as_of": {"value": "actual-cutoff"},
        "created_at": {"value": "actual-publication"},
    }
    fan = {
        "rounds": 1,
        "conflicts": [{"reason": "negative reason", "scope": "SHFE.AG2612", "counter_refs": [ref]}],
        "executions": [
            {
                "task": {"input_refs": [ref], "role": "market_regime"},
                "status": "COMPLETED",
                "reason": "retained",
                "usage": {"tokens": 12},
                "output": {
                    "evidence_refs": [ref],
                    "counter_evidence_refs": [ref],
                    "claims": [{"value": "REJECT", "scope": "daily-close", "evidence_refs": [ref]}],
                    "warnings": ["research only"],
                    "unknowns": ["current edge"],
                },
            }
        ],
    }
    original = deepcopy(fan)
    compact = compact_model_fan_in(fan)
    assert expand_model_fan_in(compact) == original
    assert compact["model_view_reference_table"]["artifact_refs"] == [ref]
    assert (
        compact["model_view_reference_table"]["full_fan_in_sha256"]
        == hashlib.sha256(json.dumps(original, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    )
    assert fan == original
    assert len(json.dumps(compact)) < len(json.dumps(original))
    compact["model_view_reference_table"]["artifact_refs"][0]["artifact_kind"] = "changed-model-only"
    assert fan == original


def test_synthesis_legacy_or_nonrepeated_reference_structures_remain_unchanged():
    from futures_agent_os.agent_orchestration.research_model_view import compact_model_fan_in

    old = {"executions": [{"output": {"claims": [{"value": "legacy"}]}}], "conflicts": []}
    assert compact_model_fan_in(old) == old
    compact = compact_model_fan_in(old)
    compact["conflicts"].append("new model-only item")
    assert old["conflicts"] == []


def test_opt_in_actual_successful_synthesis_dictionary_roundtrip_and_headroom_probe():
    import os
    from pathlib import Path
    from futures_agent_os.agent_orchestration.research_model_view import compact_model_fan_in

    fixture = os.environ.get("FAO_ARCH008_MODEL_VIEW_ROLE_CONTEXTS")
    if not fixture:
        pytest.skip("Explicit retained successful role contexts required")
    contexts = json.loads(Path(fixture).read_text())
    old = contexts["main_synthesize"]["content"]["input"]
    before = deepcopy(old)
    compact = {**old, "fan_in": compact_model_fan_in(old["fan_in"])}
    assert expand_model_fan_in(compact["fan_in"]) == old["fan_in"]
    assert len(json.dumps(old["fan_in"])) - len(json.dumps(compact["fan_in"])) > 1500
    assert compact["allowed_refs"] == old["allowed_refs"]
    assert compact["snapshot"] == old["snapshot"]
    assert old == before


def test_synthesis_callsite_uses_reference_view_while_domain_fan_in_and_source_remain_original(tmp_path):
    from datetime import datetime, UTC
    from test_arch_003_experts import coordinator, snapshot as expert_snapshot, Transport, MemoryJournal
    from futures_agent_os.agent_orchestration.arch_experts import _stable_fan_in

    now = datetime.now(UTC)
    full = expert_snapshot(now)
    research = snapshot()
    full.update({key: research[key] for key in ("research_bars", "research_fields", "research_bar_coverage")})
    for field in full["research_fields"].values():
        field["available_at"] = now.isoformat()
    original = deepcopy(full)
    transport = Transport()
    result = coordinator(tmp_path, now, transport).run(full, now, MemoryJournal(), "synthetic-reference-view-callsite")
    model_fan = transport.inputs["main_synthesize"]["fan_in"]
    assert expand_model_fan_in(model_fan) == _stable_fan_in(result["fan_in"])
    assert "model_view_reference_table" not in result["fan_in"]
    assert full == original
    assert transport.inputs["main_synthesize"]["allowed_refs"] == transport.inputs["main_select"][
        "allowed_refs"
    ] + sorted(result["artifact_registry"])


def multicadence_snapshot():
    source = snapshot()
    primary = {
        key: deepcopy(value)
        for key, value in source.items()
        if key.startswith("research_bar_") or key in {"research_bars", "research_fields"}
    }
    primary["research_bar_coverage"]["duration_seconds"] = 60
    for field in primary["research_fields"].values():
        field["duration_seconds"] = 60
    secondary = deepcopy(primary)
    secondary["research_bar_coverage"]["duration_seconds"] = 300
    for field in secondary["research_fields"].values():
        field["duration_seconds"] = 300
    source.update(primary)
    source["research_bar_primary_duration_seconds"] = 60
    source["research_bar_series"] = {"60": primary, "300": secondary}
    return source


def test_multicadence_model_view_keeps_both_tables_once_with_exact_source_binding_and_lag():
    source = multicadence_snapshot()
    original = deepcopy(source)
    secondary = source["research_bar_series"]["300"]
    secondary["research_bar_coverage"].update(age_seconds=900, market_freshness_evaluated=False)
    view = research_model_view(source, full_snapshot_ref="artifact:multi-current-snapshot")
    assert source["research_bars"] == original["research_bars"]
    series = view["research_bar_series"]
    assert series["60"]["primary_view_ref"] == "research_data"
    assert series["60"]["source_path"] == "research_bar_series.60"
    assert view["research_data"]["bar_table"]["columns"][:2] == ["start", "end"]
    assert [row[:2] for row in view["research_data"]["bar_table"]["rows"]] == [
        [row["start"], row["end"]] for row in source["research_bars"]
    ]
    assert series["300"]["research_data"]["bar_table"]["rows"] == view["research_data"]["bar_table"]["rows"]
    provenance = series["300"]["research_data"]["provenance"]
    assert provenance["source_snapshot_path"] == "research_bar_series.300.research_bars"
    assert provenance["research_bar_coverage"]["age_seconds"] == 900
    assert provenance["research_bar_coverage"]["market_freshness_evaluated"] is False
    assert provenance["field_metadata_common"]["duration_seconds"] == 300
    assert "research_bar_series" not in view["research_data"]["provenance"]
    assert "research_bars" not in series["300"]
    # Existing negative evidence stays visible; the new source representation adds
    # only one extra compact table, with no model/prompt/output budget changes.
    base = research_model_view(
        {
            key: value
            for key, value in source.items()
            if key not in {"research_bar_series", "research_bar_primary_duration_seconds"}
        }
    )
    assert len(json.dumps(view)) - len(json.dumps(base)) < 16000
    source["research_bar_series"]["60"]["research_bar_status"] = "NEED_MORE_DATA"
    with pytest.raises(ValueError, match="PRIMARY_BAR_SERIES_MISMATCH"):
        research_model_view(source)


def test_multicadence_missing_series_remains_visible_without_inventing_fields_or_bars():
    source = multicadence_snapshot()
    source["research_bar_series"]["300"] = {
        "research_bars": [],
        "research_fields": {},
        "research_bar_status": "NEED_MORE_DATA",
        "research_bar_decision_eligible": False,
        "research_bar_permitted_uses": [],
        "research_bar_coverage": {"duration_seconds": 300, "age_seconds": None, "required": 5, "count": 0},
    }
    view = research_model_view(source)
    missing = view["research_bar_series"]["300"]
    assert missing["research_data"]["provenance"]["research_bar_status"] == "NEED_MORE_DATA"
    assert missing["research_data"]["provenance"]["research_bar_decision_eligible"] is False
    assert missing["research_fields"] == {} and missing["research_data"]["bar_table"]["rows"] == []


def test_main_and_strategy_actual_request_builders_receive_both_compact_cadences(tmp_path):
    from datetime import datetime, UTC
    from test_arch_003_experts import coordinator, snapshot as expert_snapshot, Transport, MemoryJournal

    now = datetime.now(UTC)
    full = expert_snapshot(now)
    research = multicadence_snapshot()
    for field in research["research_fields"].values():
        field["available_at"] = now.isoformat()
    for bundle in research["research_bar_series"].values():
        for field in bundle["research_fields"].values():
            field["available_at"] = now.isoformat()
    full.update(
        {key: value for key, value in research.items() if key.startswith("research_bar") or key == "research_fields"}
    )
    original = deepcopy(full)
    transport = Transport()
    result = coordinator(tmp_path, now, transport).run(
        full, now, MemoryJournal(), "synthetic-multicadence-request-callsite"
    )
    assert result["traces"]["strategy"]["budget"]["tokens"] == 32000
    for role in ("main_select", "strategy", "main_synthesize"):
        actual_input = transport.inputs[role]["snapshot"]
        assert actual_input["research_bar_series"]["60"]["primary_view_ref"] == "research_data"
        assert len(actual_input["research_data"]["bar_table"]["rows"]) == 40
        assert len(actual_input["research_bar_series"]["300"]["research_data"]["bar_table"]["rows"]) == 40
        assert (
            actual_input["research_bar_series"]["300"]["research_data"]["provenance"]["field_metadata_common"][
                "duration_seconds"
            ]
            == 300
        )
    assert full == original


def test_multicadence_repeated_review_research_dictionary_roundtrips_every_fact_and_counterevidence():
    source = multicadence_snapshot()
    repeated = {
        "freeze": {
            "hypothesis": {"statement": "retained", "falsifier": "retained-counter"},
            "scope": "exact-contract",
            "source_manifest": {"sha256": "full-source"},
        },
        "result": {"verdict": "REJECT", "hypothesis_supported": False, "data_gaps": ["no future evidence"]},
        "available_at": "actual-acquisition",
    }
    source["trade_review_inputs"] = [
        {
            "review_ref": str(i),
            "facts": {"review": {"findings": [str(i)]}, "ledger": [str(i)], "later_research": deepcopy(repeated)},
        }
        for i in range(3)
    ]
    original = deepcopy(source)
    view = research_model_view(source)
    table = view["trade_review_research_reference_table"]
    assert table["values"] == [repeated]
    assert len(table["source_bindings"][0]["source_paths"]) == 3
    expanded = deepcopy(view["trade_review_inputs"])
    for review in expanded:
        value = review["facts"]["later_research"]
        review["facts"]["later_research"] = deepcopy(table["values"][value["review_research_ref_index"]])
    assert expanded == original["trade_review_inputs"]
    assert source == original
    source["trade_review_inputs"][0]["facts"]["later_research"]["result"]["verdict"] = "ACCEPT"
    changed = research_model_view(source)
    assert changed["trade_review_inputs"][0]["facts"]["later_research"]["result"]["verdict"] == "ACCEPT"
    assert changed["trade_review_research_reference_table"]["values"][0]["result"]["verdict"] == "REJECT"
