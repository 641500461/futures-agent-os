"""The missing-data experiment cannot masquerade as a profitable backtest."""

from copy import deepcopy
from datetime import datetime

import pytest

from futures_agent_os.learning_review.arch_learning import digest
from futures_agent_os.learning_review.lh_i_followup_inputs import attach_followup
from futures_agent_os.learning_review.live_trade_reviews import validate_trade_review_inputs
from futures_agent_os.agent_orchestration.arch_experts import _validate_trade_review_consumption
from futures_agent_os.research_experiment.lh_i_followup import (
    SCOPE,
    FREEZE_MODE,
    freeze_followup,
    assess_coverage,
)

FREEZE_AT = "2026-11-12T02:00:00+00:00"
RESULT_AT = "2026-11-12T02:00:01+00:00"


def reviews():
    result = []
    for index in range(3):
        facts = {
            "review": {"episode_id": f"maint003:{index}"},
            "executions": [{"fill_id": str(index)}],
            "ledger": [{"entry_id": str(index)}],
        }
        result.append(
            {
                "review_ref": f"trade-review:{index}",
                "source_episode_key": f"maint003:{index}",
                "account_id": "simulation_account_test",
                "instrument": "DCE.I2701",
                "decision_scope": SCOPE,
                "source_decision_scope": "maint003-live-pilot",
                "recorded_at": "2026-11-12T01:00:00+00:00",
                "source_event_ref": f"event:{index}",
                "source_sha256": digest(facts),
                "facts": facts,
                "implementation_kind": "DETERMINISTIC_OWNER_FACT_REVIEW",
                "activation_allowed": False,
                "qualification_changed": False,
            }
        )
    return result


def frozen():
    return freeze_followup(
        reviews(),
        frozen_at=FREEZE_AT,
        source_manifest={"coverage_kind": "SELECTED_EVENTS_ONLY", "event_refs": ["retained:1"]},
    )


def test_replay_is_equal_and_explicitly_not_strategy_test():
    value = frozen()
    result = assess_coverage(value, assessed_at=RESULT_AT)
    assert result == assess_coverage(deepcopy(value), assessed_at=RESULT_AT)
    assert result["verdict"] == "NEED_MORE_DATA"
    assert result["tested_future_opportunities"] == 0
    assert not result["strategy_backtest_completed"] and not result["hypothesis_supported"]
    assert len(result["data_gaps"]) == 4
    assert "Six original rounds" in value["hypothesis"]["development_data_use"]
    assert "either contract" in value["hypothesis"]["falsifier"]


@pytest.mark.parametrize("change", ["future", "duplicate", "different_scope", "different_instrument", "changed_facts"])
def test_freeze_refuses_unavailable_or_mismatched_sources(change):
    source = reviews()
    if change == "future":
        source[0]["recorded_at"] = "2027-01-01T00:00:00+00:00"
    elif change == "duplicate":
        source[0] = source[1]
    elif change == "different_scope":
        source[0]["decision_scope"] = "other"
    elif change == "different_instrument":
        source[0]["instrument"] = "DCE.LH2701"
    else:
        source[0]["facts"]["ledger"] = []
    with pytest.raises(ValueError):
        freeze_followup(source, frozen_at=FREEZE_AT, source_manifest={"coverage_kind": "SELECTED_EVENTS_ONLY"})


def test_execution_requires_intact_prior_freeze():
    value = frozen()
    with pytest.raises(ValueError, match="follow freeze"):
        assess_coverage(value, assessed_at=FREEZE_AT)
    value["hypothesis"]["primary_metric"] = "edited after publication"
    with pytest.raises(ValueError, match="differs"):
        assess_coverage(value, assessed_at=RESULT_AT)


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def __iter__(self):
        return iter(self.rows)

    def one_or_none(self):
        return self.rows[0] if self.rows else None


class Events:
    def __init__(self, freeze, result):
        self.freeze, self.result = freeze, result

    def execute(self, statement, parameters):
        assert "event_at<=:cutoff" in str(statement) and "actual_contract=:instrument" in str(statement)
        row = self.freeze if parameters["mode"] == FREEZE_MODE else self.result
        return Rows([row] if row and row["event_at"] <= parameters["cutoff"] else [])


def event_pair():
    value = frozen()
    result = assess_coverage(value, assessed_at=RESULT_AT)
    return (
        {"event_id": "freeze:1", "event_at": datetime.fromisoformat(FREEZE_AT), "payload": {"artifact": value}},
        {
            "event_id": "result:1",
            "event_at": datetime.fromisoformat(RESULT_AT),
            "payload": {"freeze_event_ref": "freeze:1", "artifact": result},
        },
    )


def test_later_container_keeps_original_owner_facts_and_availability():
    source = reviews()
    before = deepcopy(source)
    freeze, result = event_pair()
    cutoff = datetime.fromisoformat(RESULT_AT)
    attached = attach_followup(Events(freeze, result), source, as_of=cutoff)
    assert source == before
    for old, new in zip(source, attached, strict=True):
        assert new["review_ref"] != old["review_ref"]
        assert new["recorded_at"] == RESULT_AT
        assert new["facts"]["original_trade_review_provenance"]["recorded_at"] == old["recorded_at"]
        for key in ("review", "executions", "ledger"):
            assert new["facts"][key] == old["facts"][key]
    validate_trade_review_inputs(
        {
            "snapshot_at": RESULT_AT,
            "account_id": source[0]["account_id"],
            "instrument": "DCE.I2701",
            "decision_scope": SCOPE,
            "trade_review_inputs": attached,
        }
    )
    assert attach_followup(Events(freeze, result), source, as_of=datetime.fromisoformat(FREEZE_AT)) == source


def test_installed_main_cites_new_container_refs_while_inner_refs_remain_provenance():
    freeze, result = event_pair()
    attached = attach_followup(Events(freeze, result), reviews(), as_of=datetime.fromisoformat(RESULT_AT))
    snapshot = {
        "snapshot_at": RESULT_AT,
        "account_id": attached[0]["account_id"],
        "instrument": "DCE.I2701",
        "decision_scope": SCOPE,
        "trade_review_inputs": attached,
    }
    # Existing revision5 consumes the wrapper review_ref, not nested artifact refs.
    _validate_trade_review_consumption(
        {"evidence_refs": [item["review_ref"] for item in attached], "counter_evidence_refs": []},
        {"snapshot": snapshot},
    )
    with pytest.raises(ValueError, match="failed to cite"):
        _validate_trade_review_consumption(
            {"evidence_refs": ["result:1", "freeze:1"], "counter_evidence_refs": []},
            {"snapshot": snapshot},
        )


@pytest.mark.parametrize("change", ["missing_freeze", "other_account", "edited_result", "future_assessment"])
def test_unlinked_or_wrong_scoped_results_do_not_change_normal_reader(change):
    freeze, result = event_pair()
    if change == "missing_freeze":
        freeze = None
    elif change == "other_account":
        freeze["payload"]["artifact"]["account_id"] = "another-account"
    elif change == "edited_result":
        result["payload"]["artifact"]["verdict"] = "SUPPORTED"
    else:
        result["payload"]["artifact"]["assessed_at"] = "2027-01-01T00:00:00+00:00"
    assert attach_followup(Events(freeze, result), reviews(), as_of=datetime.fromisoformat(RESULT_AT)) == reviews()
