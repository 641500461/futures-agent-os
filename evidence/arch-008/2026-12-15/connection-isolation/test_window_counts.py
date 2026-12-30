"""Terminal workflow accounting tests. No provider or database access."""

from copy import deepcopy
from window_counts import summary, STATES
import pytest


def row(k, calls, result, orders=(), fills=()):
    return dict(run_id=k, calls=calls, results=[result], orders=list(orders), fills=list(fills))


def call(role, **override):
    fields = dict(
        task_key=role,
        implementation_kind="LLM_PROVIDER",
        status="COMPLETED",
        decision="NO_TRADE",
        provider_status="completed",
        provider_timed_out=False,
    )
    return {**fields, **override}


def failed(role, **overrides):
    return {
        **call(
            role,
            status="DEFERRED",
            decision=None,
            provider_status="failed",
            failure_code="LocalProviderDeadlineExceeded",
            timeout_classification="LOCAL_TRANSPORT_TIMER",
        ),
        **overrides,
    }


def test_unavailable_workflows_and_unique_orders_are_counted_once():
    runs = [
        row("a", [failed("strategy"), failed("main_synthesize")], {"decision": "DEFER"}),
        row("b", [], {"failure_code": "RECOVERY_STRATEGY_DATA_BLOCKED"}),
        row("c", [], {"failure_code": "OPERATOR_NEW_OPEN_WATCH_WINDOW_CLOSED"}),
        row("d", [call("strategy")], {"decision": "DEFER"}),
        row("e", [failed("strategy", validation_code="PROVIDER_PROFILE_MISMATCH")], {}),
        row(
            "f",
            [call("strategy", decision="CANDIDATE"), call("pre_trade_critic", critic_verdict="PASS")],
            {"candidate_ready": True},
            ["o", "o"],
            ["f", "f"],
        ),
    ]
    old = deepcopy(runs)
    s = summary(runs)
    assert old == runs
    assert [s[k] for k in STATES] == [2, 1, 1, 1, 1]
    assert sum(s[k] for k in STATES) == s["flows"] == 6
    assert s["model_no_trade"] == s["critic_pass"] == s["model_candidates"] == s["nominating_workflows"] == 1
    assert s["model_assessments"] == 2 and s["model_defer"] == 0
    assert s["ready"] == s["linked_orders"] == s["linked_fills"] == 1


@pytest.mark.parametrize("role", ["pre_trade_critic", "portfolio", "risk_analyst", "main_synthesize"])
def test_carry_only_completed_part_of_chain(role):
    v = summary(
        [
            row(
                "g",
                [call("strategy", decision="CANDIDATE"), failed(role, availability_issue="LOCAL_TIMEOUT")],
                {"evaluation_status": "NOT_EVALUATED", "candidate_ready": False},
            )
        ]
    )
    assert v["completed"] == v["unfinished_chain_after_completed_assessment"] == v["model_candidates"] == 1
    assert v["model_availability_flags"] == v["not_evaluated_marker"] == 1
    assert v["ready"] == v["unavailable"] == v["linked_orders"] == 0


def test_rule_nomination_is_not_a_completed_model_assessment():
    v = summary(
        [
            row(
                "r",
                [failed("main_select", availability_issue="TRANSPORT_UNAVAILABLE")],
                {
                    "rule_candidate": {"direction": "SHORT"},
                    "rule_version": "lh-structural-range-reversal/1",
                    "evaluation_status": "NOT_EVALUATED",
                    "candidate_ready": False,
                },
            )
        ]
    )
    assert v["completed"] == v["nominating_workflows"] == v["rule_candidates"] == 1
    assert v["model_assessments"] == v["model_candidates"] == v["ready"] == 0


def test_duplicate_workflow_cannot_pad_totals():
    r = row("a", [call("strategy", decision="DEFER")], {})
    with pytest.raises(AssertionError):
        summary([r, deepcopy(r)])
