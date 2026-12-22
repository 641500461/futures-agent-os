from copy import deepcopy
from datetime import UTC, datetime

import pytest
import futures_agent_os.channel_gateway.feishu_main_activity as module


def call(role="strategy", **fields):
    value = dict(
        task_key=role,
        implementation_kind="LLM_PROVIDER",
        status="COMPLETED",
        failure_code=None,
        validation_code=None,
        provider_status="completed",
        provider_timed_out=False,
        deadline_exceeded=None,
        timeout_classification=None,
        decision="NO_TRADE",
    )
    value.update(fields)
    return value


def run(calls=(), results=(), **fields):
    value = dict(
        run_id="r",
        instrument="DCE.I2701",
        run_status="DEFERRED",
        updated_at=datetime(2026, 12, 15, tzinfo=UTC).isoformat(),
        calls=list(calls),
        results=list(results),
        orders=[],
        fills=[],
    )
    value.update(fields)
    return value


def summary(runs):
    return module.daily_activity_text(runs, ("DCE.I2701", "DCE.C2701", "DCE.LH2701"), "private")


@pytest.mark.parametrize("instrument", ["DCE.I2701", "DCE.C2701"])
@pytest.mark.parametrize(
    "issue", ["WORKSPACE_ROUTING_UNAVAILABLE", "TRANSPORT_UNAVAILABLE", "LOCAL_TIMEOUT", "PROVIDER_UNAVAILABLE"]
)
def test_unavailable_main_selection_is_not_an_active_decision(instrument, issue):
    r = run(
        [call("main_select", status="DEFERRED", failure_code="Error", availability_issue=issue)],
        [{"evaluation_status": "NOT_EVALUATED", "decision": "DEFER"}],
        instrument=instrument,
    )
    text = summary([r, deepcopy(r)])
    assert "新增流程1轮" in text
    assert "完成判断0轮" in text and "模型调用超时或服务不可用1轮" in text
    assert "主动不交易" not in text and "暂缓1轮" not in text
    assert "断网" not in text


@pytest.mark.parametrize("late_role", ["research", "pre_trade_critic", "arch007:strategy_plan"])
def test_later_or_optional_failure_preserves_strategy_candidate(late_role):
    r = run(
        [
            call(decision="CANDIDATE"),
            call(late_role, status="DEFERRED", failure_code="TimeoutError", availability_issue="LOCAL_TIMEOUT"),
        ],
        [{"candidate_ready": False}],
    )
    text = summary([r])
    assert "完成判断1轮" in text and "模型调用超时或服务不可用0轮" in text
    assert "其中1轮提出候选" in text


def test_actual_rule_candidate_survives_main_outage():
    r = run(
        [call("main_select", status="DEFERRED", failure_code="Error", availability_issue="TRANSPORT_UNAVAILABLE")],
        [
            {
                "rule_candidate": {"direction": "LONG"},
                "rule_version": "lh-structural-range-reversal/1",
                "candidate_ready": False,
            }
        ],
        instrument="DCE.LH2701",
    )
    text = summary([r])
    assert "规则触发候选1轮" in text and "完成判断1轮" in text


@pytest.mark.parametrize(
    "extra",
    [
        {"failure_code": "ValueError"},
        {"failure_code": "TimeoutError", "timeout_classification": "ELAPSED_DEADLINE_INFERENCE"},
        {"failure_code": "ValueError", "validation_code": "STRATEGY_MAX_LOSS_INVALID"},
        {"availability_issue": "PRIVATE_LABEL", "failure_code": "ValueError"},
    ],
)
def test_unknown_format_quota_or_elapsed_timeout_is_not_disconnect(extra):
    r = run([call("main_select", status="DEFERRED", **extra)])
    text = summary([r])
    assert "模型调用超时或服务不可用0轮" in text
    assert "PRIVATE_LABEL" not in text


@pytest.mark.parametrize("fields", [{"timeout_classification": "LOCAL_TRANSPORT_TIMER"}, {"provider_status": "failed"}])
def test_old_strict_unavailable_evidence_counts_without_claiming_network(fields):
    r = run([call("main_select", status="DEFERRED", failure_code="Error", **fields)])
    text = summary([r])
    assert "模型调用超时或服务不可用1轮" in text and "断网" not in text


def test_optional_only_outage_does_not_invent_main_path_unavailability():
    r = run([call("research", status="DEFERRED", failure_code="Error", availability_issue="TRANSPORT_UNAVAILABLE")])
    assert "模型调用超时或服务不可用0轮" in summary([r])


def test_explicit_not_evaluated_without_availability_is_not_active_defer():
    r = run([call("main_select")], [{"evaluation_status": "NOT_EVALUATED", "decision": "DEFER"}])
    text = summary([r])
    assert "尚未评估1轮" in text and "暂缓1轮" not in text
    assert "模型调用超时或服务不可用0轮" in text


def test_main_completed_cannot_mask_later_strategy_outage():
    r = run(
        [
            call("main_select"),
            call(status="DEFERRED", failure_code="Error", availability_issue="TRANSPORT_UNAVAILABLE"),
        ],
        [{"decision": "NO_TRADE"}],
    )
    assert "模型调用超时或服务不可用1轮" in summary([r])


def test_conflicting_or_success_with_availability_issue_is_unknown_not_nomination():
    r = run([call(decision="CANDIDATE", availability_issue="TRANSPORT_UNAVAILABLE")])
    text = summary([r])
    assert "完成判断0轮" in text and "其中1轮提出候选" not in text
    r = run([call(), call(status="DEFERRED", failure_code="Error", availability_issue="TRANSPORT_UNAVAILABLE")])
    assert "完成判断0轮" in summary([r])
    assert "模型调用超时或服务不可用0轮" in summary([r])


def test_rule_no_candidate_is_still_completed_not_unassessed():
    r = run(
        [],
        [
            {
                "rule_version": "lh-structural-range-reversal/1",
                "long_check": "NO_CANDIDATE",
                "short_check": "NO_CANDIDATE",
                "candidate_ready": False,
                "decision": "NO_TRADE",
            }
        ],
        instrument="DCE.LH2701",
    )
    text = summary([r])
    assert "完成判断1轮" in text and "不交易1轮" in text


def test_new_availability_fields_are_scalar_projections():
    import inspect

    source = inspect.getsource(module.activity_sources)
    assert "content->>'availability_issue' AS availability_issue" in source
    assert "content->>'evaluation_status' AS evaluation_status" in source


def test_no_sensitive_availability_payload_or_network_inference():
    c = call(
        "main_select",
        status="DEFERRED",
        failure_code="PRIVATE_CODE",
        availability_issue="LOCAL_TIMEOUT",
        provider_receipt={"secret": "PRIVATE_SECRET"},
        summary="PRIVATE_BOOK",
    )
    text = summary([run([c])])
    assert "PRIVATE" not in text and "断网" not in text and len(text) < 1200


@pytest.mark.parametrize(
    "instrument",
    [
        "DCE.I2701",
        "CZCE.CF701",
        "DCE.C2701",
        "DCE.M2701",
        "DCE.PP2701",
        "DCE.Y2705",
        "SHFE.AU2702",
        "SHFE.CU2701",
        "SHFE.FU2701",
    ],
)
def test_main_path_unavailability_for_current_model_instruments(instrument):
    r = run(
        [call(status="DEFERRED", failure_code="Error", availability_issue="TRANSPORT_UNAVAILABLE")],
        instrument=instrument,
    )
    text = module.daily_activity_text([r], (instrument,), "private")
    assert "模型调用超时或服务不可用1轮" in text and "完成判断0轮" in text


@pytest.mark.parametrize(
    "field,value", [("validation_code", "STRATEGY_MAX_LOSS_INVALID"), ("availability_issue", "PRIVATE_UNKNOWN")]
)
def test_conflicting_format_or_unknown_issue_does_not_relabel_legacy_provider_failure(field, value):
    c = call("main_select", status="DEFERRED", failure_code="ValueError", provider_status="failed")
    c[field] = value
    assert "模型调用超时或服务不可用0轮" in summary([run([c])])


def test_no_call_data_and_closed_window_are_not_unknown_or_completed():
    data = run(results=[{"data_gaps": ["NEED_MORE_DATA:quotes"], "decision": "DEFER"}])
    recovery = run(results=[{"failure_code": "RECOVERY_STRATEGY_DATA_BLOCKED", "decision": "DEFER"}], run_id="recovery")
    closed = run(
        results=[{"failure_code": "OPERATOR_NEW_OPEN_WATCH_WINDOW_CLOSED", "decision": "DEFER"}], run_id="closed"
    )
    text = summary([data, recovery, closed])
    assert "其中完成判断0轮" in text and "资料不足2轮" in text
    assert "非开仓时段1轮" in text and "其他待核实0轮" in text
    assert "暂缓3轮" not in text


@pytest.mark.parametrize("decision", ["DEFER", "NO_TRADE"])
def test_validated_main_select_and_synthesis_without_strategy_can_complete(decision):
    select = call("main_select", decision=decision, strategy_requested=False)
    synth = call("main_synthesize", decision=decision)
    r = run([select, synth], [{"decision": decision, "candidate_ready": False}])
    assert "其中完成判断1轮" in summary([r])
    select["strategy_requested"] = True
    assert "其中完成判断0轮" in summary([r])
    select["strategy_requested"] = None
    assert "其中完成判断0轮" in summary([r])


def test_flow_defer_is_not_a_completed_model_judgment():
    r = run(results=[{"decision": "DEFER"}])
    assert "其中完成判断0轮" in summary([r])
    assert "其他待核实1轮" in summary([r])
    r = run([call("main_select", strategy_requested=False)], [{"decision": "NO_TRADE"}])
    assert "其中完成判断0轮" in summary([r])


def test_preview_shape_117_runs_stays_partitioned():
    runs = []
    for i in range(107):
        runs.append(
            run(
                [call("main_select", status="DEFERRED", failure_code="Error", availability_issue="LOCAL_TIMEOUT")],
                run_id=str(i),
            )
        )
    for i in range(9):
        runs.append(run(results=[{"failure_code": "RECOVERY_STRATEGY_DATA_BLOCKED"}], run_id="gap" + str(i)))
    runs.append(run(results=[{"data_gaps": ["NEED_MORE_DATA:quotes"]}], run_id="last-gap"))
    text = summary(runs)
    assert (
        "新增流程117轮，其中完成判断0轮，模型调用超时或服务不可用107轮，资料不足10轮，非开仓时段0轮，其他待核实0轮。"
        in text
    )
    assert len(text) < 1200


@pytest.mark.parametrize(
    "code",
    [
        "badRequest",
        "unauthorized",
        "contextWindowExceeded",
        "sandboxError",
        "usageLimitExceeded",
        "sessionBudgetExceeded",
        "cyberPolicy",
        "threadRollbackFailed",
    ],
)
@pytest.mark.parametrize("issue", [None, "PROVIDER_UNAVAILABLE"])
def test_provider_terminal_non_connection_errors_not_unavailable(code, issue):
    c = call(
        "main_select",
        status="DEFERRED",
        failure_code="ValueError",
        provider_status="failed",
        provider_failure_code=code,
        availability_issue=issue,
    )
    text = summary([run([c])])
    assert "模型调用超时或服务不可用0轮" in text
    assert "其他待核实1轮" in text
    assert code not in text


@pytest.mark.parametrize("decision", ["NO_TRADE", "DEFER"])
def test_explicit_empty_roles_is_legal_completed_main_only_path(decision):
    r = run(
        [call("main_select", decision=decision, strategy_requested=False, roles_empty=True)],
        [{"decision": decision, "candidate_ready": False}],
    )
    assert "其中完成判断1轮" in summary([r])


@pytest.mark.parametrize(
    "change",
    [
        "missing_empty",
        "nonempty_roles",
        "strategy_requested",
        "scan_mismatch",
        "scan_failure",
        "not_evaluated",
        "other_call",
        "select_failure",
        "missing_scan",
    ],
)
def test_empty_roles_completion_requires_exact_source_and_matching_scan(change):
    select = call("main_select", decision="NO_TRADE", strategy_requested=False, roles_empty=True)
    r = run([select], [{"decision": "NO_TRADE", "candidate_ready": False}])
    if change == "missing_empty":
        select.pop("roles_empty")
    if change == "nonempty_roles":
        select["roles_empty"] = False
    if change == "strategy_requested":
        select["strategy_requested"] = True
    if change == "scan_mismatch":
        r["results"][0]["decision"] = "DEFER"
    if change == "scan_failure":
        r["results"][0]["failure_code"] = "Error"
    if change == "not_evaluated":
        r["results"][0]["evaluation_status"] = "NOT_EVALUATED"
    if change == "other_call":
        r["calls"].append(call("research"))
    if change == "select_failure":
        select["failure_code"] = "Error"
    if change == "missing_scan":
        r["results"] = []
    assert "其中完成判断0轮" in summary([r])


def test_materialized_query_trimming_preserves_only_original_scoped_rows():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(module.activity_sources))
    strings = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    calls = next(sql for sql in strings if "/* activity:calls */" in sql)
    results = next(sql for sql in strings if "/* activity:results */" in sql)
    for sql, removed, table in (
        (calls, "input", "agent_shadow.expert_trace"),
        (results, "traces", "agent_shadow.artifact"),
    ):
        inner, outer = sql.split("SELECT /* activity:")
        assert inner.startswith("WITH selected AS MATERIALIZED")
        assert (
            f"CASE WHEN jsonb_typeof(content)='object' THEN content-'{removed}' ELSE '{{}}'::jsonb END AS content"
            in inner
        )
        assert f"FROM {table}" in inner
        assert "run_id=ANY(CAST(:runs AS uuid[]))" in inner
        assert f"content-'{removed}'" not in outer
        assert "FROM selected" in outer
    assert "task_key<>'arch007:producer-claim'" in calls.split("SELECT /* activity:")[0]
    assert "WHERE content->>'implementation_kind'='LLM_PROVIDER'" in calls
    assert "kind='OPPORTUNITY_SCAN'" in results.split("SELECT /* activity:")[0]
    assert "SET LOCAL statement_timeout = '10s'" in strings


def test_results_performance_edit_keeps_projection_aliases_and_no_extra_payloads():
    import ast
    import inspect
    import re

    source = ast.parse(inspect.getsource(module.activity_sources))
    sql = next(
        node.value
        for node in ast.walk(source)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "/* activity:results */" in node.value
    )
    projection = sql.split("SELECT /* activity:results */")[1].split("FROM selected")[0]
    assert re.findall(r" AS ([a-z_]+)", projection) == [
        "decision",
        "failure_code",
        "summary",
        "research_summary",
        "owner_reason",
        "owner_outcome",
        "candidate_ready",
        "evaluation_status",
        "rule_candidate",
        "rule_version",
        "rule_input_failure",
        "long_check",
        "short_check",
        "proposal_gaps",
        "data_gaps",
    ]
    assert "traces" not in projection and " AS content" not in projection


@pytest.mark.parametrize(
    "marker",
    [
        {"validation_code": "PROVIDER_PROFILE_MISMATCH"},
        {"failure_code": "PROVIDER_PROFILE_MISMATCH"},
        {"validation_code": "OTHER_VALIDATION_ERROR"},
        *(
            {"provider_failure_code": code}
            for code in (
                "badRequest",
                "unauthorized",
                "contextWindowExceeded",
                "sandboxError",
                "usageLimitExceeded",
                "sessionBudgetExceeded",
                "cyberPolicy",
                "threadRollbackFailed",
            )
        ),
    ],
)
def test_nomination_validation_or_non_connection_terminal_error_precedes_local_timer(marker):
    c = call(status="DEFERRED", failure_code="ValueError", timeout_classification="LOCAL_TRANSPORT_TIMER")
    c.update(marker)
    text = summary([run([c])])
    assert "1轮本地超时" not in text
    assert "其中1轮提出候选" not in text
    assert "1轮提名状态待核实" in text


def test_amount_hint_and_completed_judgment_survive_later_availability_problem():
    amount = call(
        status="DEFERRED",
        failure_code="ValueError",
        timeout_classification="LOCAL_TRANSPORT_TIMER",
        validation_code="STRATEGY_MAX_LOSS_INVALID",
    )
    assert "1轮保护金额格式有误" in summary([run([amount])])
    assert "1轮本地超时" not in summary([run([amount])])
    c = call(decision="CANDIDATE")
    late = call("pre_trade_critic", status="DEFERRED", failure_code="Error", availability_issue="LOCAL_TIMEOUT")
    text = summary([run([c, late])])
    assert "其中完成判断1轮" in text and "其中1轮提出候选" in text


@pytest.mark.parametrize(
    "marker", [{"validation_code": "PROVIDER_PROFILE_MISMATCH"}, {"provider_failure_code": "usageLimitExceeded"}]
)
def test_nominally_completed_but_conflicting_terminal_evidence_is_not_valid_nomination(marker):
    c = call(decision="CANDIDATE")
    c.update(marker)
    assert "其中1轮提出候选" not in summary([run([c])])


@pytest.mark.parametrize(
    "failure", ["PROVIDER_PROFILE_MISMATCH", "PROVIDER_POLICY_VIOLATION", "PROVIDER_RECEIPT_INVALID"]
)
@pytest.mark.parametrize("issue", [None, "LOCAL_TIMEOUT"])
def test_explicit_provider_validation_failures_are_unknown_in_both_displays(failure, issue):
    c = call(
        status="DEFERRED",
        failure_code=failure,
        timeout_classification="LOCAL_TRANSPORT_TIMER",
        availability_issue=issue,
    )
    r = run([c])
    assert module._daily_evaluation_states([r]) == {"r": "unknown"}
    assert module._nomination_summary([r]) == "模型完成0轮策略判断。另有1轮提名状态待核实，均未计入有效提名。"


def test_unaffected_nomination_summary_has_literal_expected_text():
    c = call(decision="CANDIDATE")
    assert module._nomination_summary([run([c])]) == "模型完成1轮策略判断，其中1轮提出候选。"
    c = call(status="DEFERRED", failure_code="TimeoutError", timeout_classification="LOCAL_TRANSPORT_TIMER")
    assert module._nomination_summary([run([c])]) == "模型完成0轮策略判断。另有1轮本地超时，均未计入有效提名。"
