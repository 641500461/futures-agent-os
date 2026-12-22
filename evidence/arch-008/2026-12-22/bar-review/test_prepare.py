"""Scope and policy tests use synthetic daily labels, never research approvals."""

from copy import deepcopy
import json

import pytest

from futures_agent_os.agent_orchestration import bar_review as review
from prepare import BASE, COSTS, detached, validate, replay_held, Disconnected, ExpertShadowCoordinator
from screen import decide, pick
from test_screen import fake


def trial_report():
    good = [fake(day="2026-09-20")] * 12
    a, b = [fake(day="2026-10-22")] * 10, [fake(day="2026-12-21")] * 11
    passing = decide(pick(good), good, a, b)
    held = decide(pick(good), good, a, [fake(-25, day="2026-12-21")] * 11)
    instruments = {i: deepcopy(passing if i == "DCE.I2701" else held) for i in COSTS}
    return dict(calendar=[[], [], ["2026-12-21"]], instruments=instruments, execution_authority=False)


def test_both_outcomes_stay_detached_without_an_independent_review():
    scope = json.loads(BASE.read_text())["profile"]
    scope["lh_deterministic_entry"] = {"test": "never-copy-this"}
    scope["unrelated"] = True
    original = deepcopy(scope)
    policy = detached(scope, trial_report(), "0" * 64)
    assert scope == original and "unrelated" not in policy and "lh_deterministic_entry" not in policy
    assert set(policy[review.KEY]["instruments"]) == set(COSTS)
    assert len(policy["strategy_data_contracts"]) == len(COSTS)
    assert validate(policy) == {"INDEPENDENT_REVIEW_REQUIRED": 1, "HISTORICAL_SCREEN_NOT_PASSED": 9}
    graph = ExpertShadowCoordinator(Disconnected(), Disconnected(), Disconnected(), policy)
    for instrument in COSTS:
        s = dict(
            instrument=instrument,
            account_id="synthetic",
            decision_scope=review.SCOPE,
            snapshot_at="2026-12-22T01:10:03+00:00",
            trading_date="2026-12-22",
            purpose="RESEARCH",
            quote_records=[],
            session="DAY",
            phase_start="2026-12-22T01:00:00+00:00",
            phase_end="2026-12-22T02:15:00+00:00",
        )
        binding = review.binding(s, policy)
        assessment = graph.strategy_data_registry.assess(binding, s)
        replay_held(graph, s, review.evaluate(s, policy, assessment))
    policy[review.KEY]["instruments"]["DCE.I2701"]["independent_review_ref"] = "not-authorized"
    with pytest.raises(ValueError, match="UNEXPECTED_APPROVAL"):
        validate(policy)


@pytest.mark.parametrize("defect", ("future", "missing", "authority", "flag", "fee", "binding"))
def test_reject_wrong_report_or_unjustified_promotion(defect):
    scope = json.loads(BASE.read_text())["profile"]
    data = trial_report()
    score = data["instruments"]["DCE.I2701"]
    if defect == "future":
        data["calendar"][2][-1] = "2027-01-01"
    elif defect == "missing":
        del data["instruments"]["DCE.M2701"]
    elif defect == "authority":
        data["execution_authority"] = True
    elif defect == "flag":
        score["status"] = "HOLD"
    elif defect == "fee":
        score["test"]["paths"]["180"]["net"]["2"] = "-7"
    elif defect == "binding":
        scope["strategy_data_contracts"] = [
            c for c in scope["strategy_data_contracts"] if c["instrument"] != "DCE.I2701"
        ]
    with pytest.raises(ValueError):
        detached(scope, data, "0" * 64)
