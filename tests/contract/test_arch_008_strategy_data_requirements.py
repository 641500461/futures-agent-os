"""Synthetic strategies prove isolation, never qualify or activate a strategy."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from futures_agent_os.agent_orchestration.strategy_data_requirements import (
    DataRequirement,
    StrategyDataContract,
    StrategyDataRegistry,
)

NOW = datetime(2026, 11, 12, 6, 59, tzinfo=UTC)
BINDING = {
    "hypothesis_ref": "fixture:qualified",
    "strategy_ref": "fixture:quote",
    "strategy_version": "1",
    "scope": {"instrument": "DCE.LH2701", "decision_scope": "main-lh-i-simulation"},
    "horizon": "minute",
}


def contract(**changes):
    return replace(
        StrategyDataContract(
            strategy_ref=BINDING["strategy_ref"],
            strategy_version="1",
            horizon="minute",
            instrument="DCE.LH2701",
            decision_scope="main-lh-i-simulation",
            requirements=(DataRequirement("quotes", 60, 2, 120),),
            requires_regime=False,
            requires_research=False,
            qualification_ref="fixture:existing-qualification",
            hypothesis_ref="fixture:qualified",
            source="qualified_ram_q4_bid_ask_quotes",
            purpose="CURRENT_SIMULATION_PROPOSAL_ANALYSIS_ONLY",
        ),
        **changes,
    )


def snapshot():
    points = [NOW - timedelta(seconds=60), NOW]
    return {
        "snapshot_at": NOW.isoformat(),
        "instrument": "DCE.LH2701",
        "source": "qualified_ram_q4_bid_ask_quotes",
        "decision_scope": "main-lh-i-simulation",
        "trading_day": "2026-11-12",
        "session_id": "afternoon",
        "research_fields": {
            "quotes": {
                "purpose": "RESEARCH",
                "licensed": True,
                "is_trade_data": False,
                "instrument": "DCE.LH2701",
                "source_ref": "fixture:quotes",
                "available_at": NOW.isoformat(),
                "duration_seconds": 60,
                "decision_eligible": True,
                "permitted_uses": ["SIMULATION_DECISION"],
                "value": [1, 2],
                "sample_times": [point.isoformat() for point in points],
                "trading_day": "2026-11-12",
                "session_id": "afternoon",
                "complete": True,
            }
        },
        "research_experiment_results": [
            {"binding": {**BINDING, "hypothesis_ref": "other"}, "verdict": "NEED_MORE_DATA"}
        ],
    }


def test_unrelated_research_does_not_block_registered_candidate():
    assert StrategyDataRegistry((contract(),)).assess(BINDING, snapshot())["gaps"] == []


def test_bound_incomplete_research_blocks_only_its_strategy():
    data = snapshot()
    data["research_experiment_results"] = [{"binding": BINDING, "verdict": "NEED_MORE_DATA"}]
    assert "BOUND_RESEARCH_NEED_MORE_DATA" in str(StrategyDataRegistry((contract(),)).assess(BINDING, data)["gaps"])


@pytest.mark.parametrize("field", ["ohlcv", "volume", "open_interest"])
def test_quote_window_cannot_satisfy_trade_fields(field):
    required = contract(requirements=(DataRequirement(field, 60, 2, 120),))
    assert StrategyDataRegistry((required,)).assess(BINDING, snapshot())["gaps"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("instrument", "DCE.I2701"),
        ("trading_day", "2026-11-11"),
        ("session_id", "morning"),
        ("complete", False),
        ("available_at", (NOW + timedelta(seconds=1)).isoformat()),
        ("sample_times", [(NOW - timedelta(seconds=120)).isoformat(), NOW.isoformat()]),
        ("permitted_uses", ["RESEARCH_ONLY"]),
        ("decision_eligible", False),
    ],
)
def test_window_identity_pit_completeness_and_use_fail_closed(field, value):
    data = snapshot()
    data["research_fields"]["quotes"][field] = value
    assert StrategyDataRegistry((contract(),)).assess(BINDING, data)["gaps"]


def test_new_complete_window_recovers_without_poisoning_history():
    registry = StrategyDataRegistry((contract(),))
    broken = snapshot()
    broken["research_fields"]["quotes"]["complete"] = False
    assert registry.assess(BINDING, broken)["gaps"]
    recovered = snapshot()
    recovered["trading_day"] = "2026-11-13"
    recovered["session_id"] = "morning"
    recovered["research_fields"]["quotes"].update(trading_day="2026-11-13", session_id="morning")
    assert registry.assess(BINDING, recovered)["gaps"] == []


def test_undeclared_unknown_empty_requirements_and_changed_binding_fail_closed():
    data = snapshot()
    data["strategy_required_fields"] = []  # Model-supplied empty list has no authority.
    assert StrategyDataRegistry().assess(BINDING, data)["gaps"]
    assert StrategyDataRegistry((contract(),)).assess({**BINDING, "strategy_version": "2"}, data)["gaps"]
    with pytest.raises(ValueError):
        contract(requirements=())
    with pytest.raises(ValueError):
        DataRequirement("invented", 60, 2, 120)


def test_native_ram_suffix_recovers_after_gap_and_preserves_current_q4_limit():
    from test_main_research_window import ingress, point, project
    from futures_agent_os.shared_kernel import RecordedAt

    owner = ingress()
    for minute in (0, 2, 3):
        owner.publish(point(minute))
    current = point(3)
    event = owner.events("SHFE.AG2606", current.as_of.value)[0]
    data = {
        **project(owner, current),
        "snapshot_at": current.as_of.value.isoformat(),
        "instrument": event.instrument,
        "decision_scope": "scope",
        "trading_date": event.trading_date,
        "session": event.session,
        "phase_start": event.phase_start.isoformat(),
        "phase_end": event.phase_end.isoformat(),
    }
    declared = contract(instrument=event.instrument, decision_scope="scope")
    registry = StrategyDataRegistry((declared,))
    # The old missing 14:01 minute is irrelevant to the new complete 14:02/14:03 suffix.
    assert data["research_quote_window"]["missing_minute_buckets"] == 1
    assert not registry.assess(declared.binding, data)["gaps"]
    assert (
        owner.current(event.instrument, RecordedAt.from_datetime(current.as_of.value + timedelta(seconds=31))) is None
    )
    data["research_quote_window"]["records"][-1]["observation_sha256"] = data["research_quote_window"]["records"][-2][
        "observation_sha256"
    ]
    assert registry.assess(declared.binding, data)["gaps"]


def test_window_never_inherits_data_across_calendar_phase():
    from test_main_research_window import ingress, point, project

    owner = ingress()
    owner.publish(point(0))
    owner.publish(point(1))
    current = point(1)
    event = owner.events("SHFE.AG2606", current.as_of.value)[0]
    data = {
        **project(owner, current),
        "snapshot_at": current.as_of.value.isoformat(),
        "instrument": event.instrument,
        "decision_scope": "scope",
        "trading_date": event.trading_date,
        "session": event.session,
        "phase_start": (current.as_of.value + timedelta(seconds=1)).isoformat(),
        "phase_end": event.phase_end.isoformat(),
    }
    declared = contract(instrument=event.instrument, decision_scope="scope")
    assert StrategyDataRegistry((declared,)).assess(declared.binding, data)["gaps"]


@pytest.mark.parametrize("field", ["ohlcv", "volume", "open_interest"])
def test_real_trade_field_contract_succeeds_with_its_own_qualified_window(field):
    data = snapshot()
    facts = {**data["research_fields"]["quotes"], "is_trade_data": True}
    facts["value"] = (
        [{"open": "10", "high": "12", "low": "9", "close": "11"}] * 2 if field == "ohlcv" else ["100", "101"]
    )
    data["research_fields"] = {field: facts}
    declared = contract(requirements=(DataRequirement(field, 60, 2, 120),))
    assert not StrategyDataRegistry((declared,)).assess(declared.binding, data)["gaps"]
    facts["licensed"] = False
    assert StrategyDataRegistry((declared,)).assess(declared.binding, data)["gaps"]
