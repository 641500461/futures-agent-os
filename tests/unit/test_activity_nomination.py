from copy import deepcopy
from datetime import UTC, datetime

import pytest
import futures_agent_os.channel_gateway.feishu_main_activity as module


def call(role="strategy", **extra):
    return dict(
        task_key=role,
        implementation_kind="LLM_PROVIDER",
        status="COMPLETED",
        failure_code=None,
        validation_code=None,
        decision="CANDIDATE",
        critic_verdict=None,
        timeout_classification=None,
        provider_status="completed",
        provider_timed_out=False,
        deadline_exceeded=None,
        **extra,
    )


def run(calls):
    return dict(
        run_id="synthetic",
        instrument="DCE.C2701",
        run_status="DEFERRED",
        updated_at=datetime(2026, 12, 15, tzinfo=UTC).isoformat(),
        calls=calls,
        results=[],
        orders=[],
        fills=[],
    )


def text(calls):
    return module.daily_activity_text([run(calls)], ("DCE.C2701",), "PRIVATE_REF")


def test_nomination_is_not_ready_or_order_and_deduplicates():
    c = call()
    r = run([c, deepcopy(c)])
    output = module.daily_activity_text([r, deepcopy(r)], ("DCE.C2701",), "PRIVATE_REF")
    assert "1轮提出候选" in output
    assert "评审后可推进候选0轮" in output
    assert "模拟订单0笔、成交0笔" in output
    assert "PRIVATE_REF" not in output


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "DEFERRED"),
        ("failure_code", "ValueError"),
        ("validation_code", "STRATEGY_MAX_LOSS_INVALID"),
        ("implementation_kind", "DETERMINISTIC"),
        ("task_key", "arch007:strategy_plan"),
        ("task_key", "pre_trade_critic"),
    ],
)
def test_nonqualified_outputs_are_not_nominations(field, value):
    c = call()
    c[field] = value
    assert "1轮提出候选" not in text([c])


def test_known_invalid_amount_local_timeout_provider_failure_are_distinct():
    c = call()
    c.update(status="DEFERRED", failure_code="ValueError", validation_code="STRATEGY_MAX_LOSS_INVALID")
    assert "1轮保护金额格式有误" in text([c])
    c.update(validation_code=None, failure_code="TimeoutError", timeout_classification="LOCAL_TRANSPORT_TIMER")
    assert "1轮本地超时" in text([c])
    c.update(timeout_classification="PROVIDER_ERROR", provider_status="failed")
    assert "1轮模型服务返回失败" in text([c])
    c.update(provider_status="unknown", failure_code="ValueError")
    assert "保护金额格式有误" not in text([c])
    assert "模型服务返回失败" not in text([c])


@pytest.mark.parametrize(
    "verdict,label", [("PASS", "通过"), ("REVISE", "需修改"), ("REJECT", "拒绝"), ("DEFER", "暂缓")]
)
def test_successful_initial_critic_verdict_only(verdict, label):
    c = call("pre_trade_critic")
    c.update(decision="DEFER", critic_verdict=verdict)
    output = text([c])
    assert f"独立初审{label}1轮" in output
    assert "还需组合、风控和完整计划审核" in output
    c["failure_code"] = "ValueError"
    assert f"独立初审{label}1轮" not in text([c])
    c["failure_code"] = None
    c["task_key"] = "arch007:pre_trade_critic"
    assert f"独立初审{label}1轮" not in text([c])


def test_conflicting_trace_and_missing_result_never_assert_zero():
    c = call()
    different = call()
    different["decision"] = "NO_TRADE"
    output = text([c, different])
    assert "1轮提出候选" not in output
    assert "1轮策略记录冲突" in output
    c["decision"] = None
    output = text([c])
    assert "1轮提名状态待核实" in output
    assert "其中0轮提出候选" not in output


def test_no_free_text_or_receipt_details_are_rendered():
    c = call()
    c.update(summary="PRIVATE_QUOTE", provider_receipt={"secret": "PRIVATE_SECRET"}, validation_code="PRIVATE_LABEL")
    output = text([c])
    assert "PRIVATE" not in output


def test_added_source_fields_are_scalar_projections_and_delivery_is_unchanged():
    import ast
    import inspect
    from pathlib import Path

    source = inspect.getsource(module.activity_sources)
    for expression in (
        "content->>'implementation_kind' AS implementation_kind",
        "content#>>'{output,decision}' AS decision",
        "content#>>'{output,critic_verdict}' AS critic_verdict",
        "content#>>'{validation_failure,code}' AS validation_code",
        "content->>'timeout_classification' AS timeout_classification",
        "content#>>'{provider_receipt,status}' AS provider_status",
        "content#>'{provider_receipt,timed_out}' AS provider_timed_out",
        "content->'deadline_exceeded' AS deadline_exceeded",
    ):
        assert expression in source
    original = ast.parse(Path("src/futures_agent_os/channel_gateway/feishu_main_activity.py").read_text())
    candidate = ast.parse(inspect.getsource(module))

    def definition(tree, name):
        return next(
            node for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name == name
        )

    for name in ("FeishuMainActivityProjector", "activity_text", "_activity_kind", "_recorded_reason"):
        assert ast.dump(definition(original, name)) == ast.dump(definition(candidate, name))


def test_deterministic_lh_and_other_full_roles_do_not_count():
    c = call()
    c["implementation_kind"] = "DETERMINISTIC"
    r = run([c])
    r["instrument"] = "DCE.LH2701"
    r["results"] = [{"rule_candidate": {"direction": "LONG"}, "candidate_ready": False}]
    output = module.daily_activity_text([r], ("DCE.LH2701",), "private")
    assert "规则触发候选1轮" in output
    assert "模型策略提名" not in output
    for role in ("main_synthesize", "portfolio", "risk_analyst", "arch007:portfolio", "arch007:risk"):
        assert "模型策略提名" not in text([call(role)])


def test_iron_model_nomination_is_included_and_non_daily_instrument_excluded():
    r = run([call()])
    r["instrument"] = "DCE.I2701"
    output = module.daily_activity_text([r], ("DCE.I2701",), "private")
    assert "模型完成1轮策略判断" in output and "1轮提出候选" in output
    assert "模型策略提名" not in module.daily_activity_text([r], ("DCE.C2701",), "private")


@pytest.mark.parametrize("role", ["strategy", "pre_trade_critic"])
@pytest.mark.parametrize(
    "field,value",
    [
        ("provider_status", None),
        ("provider_status", "unknown"),
        ("provider_status", "failed"),
        ("provider_timed_out", None),
        ("provider_timed_out", True),
        ("provider_timed_out", "false"),
        ("deadline_exceeded", True),
        ("deadline_exceeded", "false"),
        ("timeout_classification", "LOCAL_TRANSPORT_TIMER"),
        ("timeout_classification", "PROVIDER_ERROR"),
        ("decision", None),
        ("decision", "invalid"),
    ],
)
def test_strict_success_requires_complete_consistent_provider_evidence(role, field, value):
    c = call(role)
    c["critic_verdict"] = "PASS"
    c[field] = value
    output = text([c])
    assert "1轮提出候选" not in output
    assert "独立初审通过1轮" not in output


def test_plain_language_summary_keeps_counts_and_separates_review():
    runs = []
    for count, changes in (
        (230, {"decision": "NO_TRADE"}),
        (28, {"status": "DEFERRED", "failure_code": "TimeoutError", "timeout_classification": "LOCAL_TRANSPORT_TIMER"}),
        (8, {"status": "DEFERRED", "failure_code": "ValueError", "provider_status": "failed"}),
        (13, {"decision": None}),
    ):
        for _ in range(count):
            c = call()
            c.update(changes)
            r = run([c])
            r["run_id"] = str(len(runs))
            runs.append(r)
    assert module._nomination_summary(runs) == (
        "模型完成230轮策略判断，其中0轮提出候选。"
        "另有28轮本地超时、8轮模型服务返回失败、13轮提名状态待核实，均未计入有效提名。"
    )
    passed = call("pre_trade_critic")
    passed["critic_verdict"] = "PASS"
    deferred = call("pre_trade_critic")
    deferred["critic_verdict"] = "DEFER"
    first, second = run([passed]), run([deferred])
    second["run_id"] = "second"
    summary = module._nomination_summary([first, second])
    assert summary == "独立初审通过1轮、暂缓1轮。初审通过后还需组合、风控和完整计划审核。"
    assert ":" not in summary and "：" not in summary and ";" not in summary and "；" not in summary
