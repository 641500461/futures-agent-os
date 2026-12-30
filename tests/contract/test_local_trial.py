from datetime import UTC, datetime

from futures_agent_os.local_trial import run_local_trial


def test_local_trial_completes_full_simulation_journey_deterministically():
    at = datetime(2026, 9, 14, 1, 0, tzinfo=UTC)
    first = run_local_trial(at).as_dict()
    second = run_local_trial(at).as_dict()
    assert first == second
    assert first["status"] == "LOCAL_TRIAL_COMPLETED"
    assert first["instrument"] == "SHFE_RB_2701"
    assert first["boundary"] == "RESEARCH_AND_SIMULATION_ONLY"
    assert first["outcome"] == "TRADE"
    assert first["steps"] == (
        "SNAPSHOT",
        "OPPORTUNITY_SCAN",
        "STRATEGY_DELIBERATION",
        "PRE_TRADE_CRITIQUE",
        "AUTHORIZATION_BASIS",
        "RISK_DECISION",
        "SIMULATED_EXECUTION",
        "POSITION_PROTECTION",
        "IMPORTANT_NOTIFICATION",
        "POST_TRADE_REVIEW",
    )
    assert first["journal_entries"] == 9
    assert first["open_fill_id"]
    assert first["protective_action_id"]
    assert first["exit_fill_id"]
    assert first["settlement_id"]


def test_local_trial_accepts_each_local_008_variety() -> None:
    at = datetime(2026, 9, 14, 1, 0, tzinfo=UTC)
    for instrument in ("SHFE_RB_2701", "DCE_I_2701", "CZCE_MA_610"):
        result = run_local_trial(at, instrument=instrument).as_dict()
        assert result["status"] == "LOCAL_TRIAL_COMPLETED"
        assert result["instrument"] == instrument
        assert result["boundary"] == "RESEARCH_AND_SIMULATION_ONLY"
