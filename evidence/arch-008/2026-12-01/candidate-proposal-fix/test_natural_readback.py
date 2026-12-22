import pytest

from natural_readback import deepest_stage


BASE = {
    "producer_pinned": True,
    "run_status": "COMPLETED",
    "fill_count": 0,
    "order_created": False,
    "owner_intent": False,
    "candidate_ready": False,
    "snapshot_expired": False,
    "data_status": "DATA_SUFFICIENT",
    "failure_code": None,
    "traces": [],
    "decision": "NO_TRADE",
}


@pytest.mark.parametrize(
    ("change", "stage"),
    [
        ({}, "NO_TRADE"),
        ({"decision": None}, "TERMINAL_WITHOUT_DECISION"),
        ({"decision": "DEFER"}, "DEFER"),
        ({"decision": "DEFER", "failure_code": "GRAPH_DEADLINE"}, "WORKFLOW_OR_MODEL_FAILURE"),
        ({"decision": "DEFER", "traces": [{"failure": "LocalProviderDeadlineExceeded"}]}, "WORKFLOW_OR_MODEL_FAILURE"),
        ({"decision": "DEFER", "data_status": "BLOCKED"}, "DATA_STOP"),
        ({"snapshot_expired": True, "failure_code": "EXPIRED_OR_NO_SOURCE"}, "DATA_STOP"),
        ({"candidate_ready": True}, "FULL_PLAN_OR_QUALIFICATION_STOP"),
        ({"candidate_ready": True, "owner_intent": True, "owner_intent_outcome": "REJECT"}, "OWNER_REJECT"),
        ({"owner_intent": True, "order_created": True, "order_status": "WORKING"}, "SIMULATED_ORDER_WORKING"),
        ({"fill_count": 1, "order_created": True, "order_status": "CANCELLED"}, "SIMULATED_FILL"),
        ({"producer_pinned": False, "run_status": "RUNNING"}, "AWAITING_PRODUCER_PIN"),
        ({"producer_pinned": False, "run_status": "FAILED"}, "ENDED_BEFORE_PRODUCER_PIN"),
    ],
)
def test_readback_distinguishes_transaction_evidence_from_research_labels(change, stage):
    assert deepest_stage(BASE | change) == stage
