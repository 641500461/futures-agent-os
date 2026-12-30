from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import RLock
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

import futures_agent_os.channel_gateway.feishu_main_activity as module

CONFIG = dict(
    schema_version="arch007-installed-runtime/2",
    account_id="simulation_account_00000000-0000-7636-a58b-971d39e5c4f2",
    decision_scope="main-scope",
    strategy_ref="strategy",
    instrument="DCE.LH2701",
    instruments=["DCE.LH2701", "DCE.I2701"],
    config_version="current",
    real_routing_enabled=False,
)
NOW = datetime(2026, 11, 19, 7, tzinfo=UTC)


def run(ref="one", *, at=NOW, instrument="DCE.LH2701", calls=None):
    return dict(
        run_id=ref,
        instrument=instrument,
        run_status="DEFERRED",
        created_at=at.isoformat(),
        updated_at=at.isoformat(),
        calls=[] if calls is None else calls,
        results=[dict(failure_code="EXPIRED_OR_NO_SOURCE")],
        orders=[],
        fills=[],
    )


class Result:
    def __init__(self, row=None):
        self.row = row

    def mappings(self):
        return self

    def one_or_none(self):
        return self.row

    def scalar_one(self):
        return self.row


class Queue:
    def __init__(self):
        self.state = None
        self.messages = []
        self.now = NOW
        self.fail = False
        self.lock = RLock()
        self.source_calls = []

    def begin(self):
        return self

    def __enter__(self):
        self.lock.acquire()
        self.backup = deepcopy((self.state, self.messages))
        return self

    def __exit__(self, kind, *args):
        if kind:
            self.state, self.messages = self.backup
        self.lock.release()

    def execute(self, query, params=None):
        sql = str(query)
        if sql.startswith("SELECT state"):
            return Result(dict(state=self.state) if self.state else None)
        if sql == "SELECT clock_timestamp()":
            return Result(self.now)
        if sql.startswith("INSERT INTO fao.feishu_main_push_state"):
            if self.fail:
                raise RuntimeError("write failed")
            self.state = json.loads(params["state"])
        return Result()


@pytest.fixture
def setup(monkeypatch):
    queue, runs = Queue(), []

    class Store:
        def __init__(self, engine):
            self.engine = engine

        def enqueue_notification(self, notification, *, connection):
            assert connection is queue
            assert notification.severity == "INFO" and notification.payload is None
            assert notification.channel == "feishu"
            queue.messages.append(notification)

    def sources(engine, config, **kw):
        queue.source_calls.append(kw)
        result = deepcopy([r for r in runs if r["run_id"] not in kw["seen_run_ids"]])
        for r in result:
            if not kw["include_details"] or (
                kw["details_since"] is not None and datetime.fromisoformat(r["updated_at"]) < kw["details_since"]
            ):
                for field in ("calls", "results", "orders", "fills"):
                    r.pop(field)
        return result

    monkeypatch.setattr(module, "PostgresGatewayStore", Store)
    monkeypatch.setattr(module, "activity_sources", sources)
    return queue, runs


def projector(queue, **kw):
    return module.FeishuMainActivityProjector(object(), queue, CONFIG, "chat", **kw)


def test_silent_baseline_then_new_actual_activity_after_hour(setup):
    q, runs = setup
    runs.append(run("historical"))
    p = projector(q)
    assert p.run_once() == 0 and q.messages == []
    assert q.state["seen"] == ["historical"]
    runs.append(run("new", at=NOW + timedelta(minutes=10)))
    q.now += timedelta(minutes=59)
    assert p.run_once() == 0 and len(q.source_calls) == 1
    q.now += timedelta(minutes=1)
    assert p.run_once() == 1 and len(q.messages) == 1
    q.now += timedelta(hours=1)
    old = deepcopy(q.state)
    assert p.run_once() == 0 and q.state == old
    # No activity at the interval boundary consumes no new interval.
    runs.append(run("next", at=q.now))
    assert p.run_once() == 1


def test_explicit_one_time_catchup_excludes_older_baseline_and_restart_does_not_replay(setup):
    q, runs = setup
    runs.extend([run("old", at=NOW - timedelta(days=1)), run("afternoon")])
    assert projector(q, bootstrap_since=NOW - timedelta(hours=2)).run_once() == 1
    assert q.state["seen"] == ["afternoon", "old"]
    assert q.state["last_digest"]["run_ids"] == ["afternoon"]
    assert "新增1轮" in q.messages[0].text
    q.now += timedelta(hours=1)
    assert projector(q, bootstrap_since=NOW - timedelta(days=3)).run_once() == 0
    assert len(q.messages) == 1


def test_no_run_no_notification_and_failed_checkpoint_rolls_back_outbox(setup):
    q, runs = setup
    p = projector(q, bootstrap_since=NOW - timedelta(hours=2))
    assert p.run_once() == 0
    q.now += timedelta(hours=1)
    assert p.run_once() == 0
    runs.append(run())
    old = deepcopy(q.state)
    q.fail = True
    with pytest.raises(RuntimeError, match="write failed"):
        p.run_once()
    assert q.state == old and q.messages == []
    q.fail = False
    assert p.run_once() == 1 and len(q.messages) == 1
    assert p.run_once() == 0


def test_two_concurrent_workers_cannot_duplicate_same_bootstrap(setup):
    q, runs = setup
    runs.append(run())
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: projector(q, bootstrap_since=NOW - timedelta(hours=2)).run_once(), range(2)))
    assert sorted(results) == [0, 1] and len(q.messages) == 1


def test_summary_separates_provider_overbudget_failure_and_no_call_shortcircuit():
    failures = [
        dict(task_key="main_select", status="DEFERRED", failure_code="ValueError", token_cap=32000, total_tokens=33000)
    ]
    text = module.activity_text(
        [run("failed", calls=failures), run("short")], tuple(CONFIG["instruments"]), "main-activity:real"
    )
    assert "新增2轮" in text and "模型异常1轮" in text and "模型用量超过本次调用上限" in text
    assert "数据不足或过期1轮" in text and "当时缺少可用行情或资料" in text
    assert "这批分析没有触发模拟下单或成交" in text and "分析未完成" in text
    assert "main-activity:real" not in text and "ValueError" not in text


def test_rejects_naive_bootstrap_live_routing_or_subhour_interval():
    with pytest.raises(ValueError, match="AWARE"):
        projector(None, bootstrap_since=datetime(2026, 11, 19))
    with pytest.raises(ValueError, match="ONE_HOUR"):
        projector(None, minimum_interval_seconds=59)
    with pytest.raises(ValueError):
        module.FeishuMainActivityProjector(None, None, CONFIG | dict(real_routing_enabled=True), "chat")


def test_order_without_fill_is_reported_as_real_work(setup):
    q, runs = setup
    pending_order = run("ordered")
    pending_order["orders"] = ["owned-working-order"]
    pending_order["fills"] = []
    runs.append(pending_order)
    assert projector(q, bootstrap_since=NOW - timedelta(hours=1)).run_once() == 1
    text = q.messages[0].text
    assert "关联模拟订单1笔、成交0笔" in text
    assert "暂无关联下单" not in text


def completed_run(ref="complete", *, decision="NO_TRADE", summary="没有符合条件的交易机会", **kw):
    item = run(ref, calls=[dict(task_key="main_select", status="COMPLETED")], **kw)
    item["run_status"] = "COMPLETED"
    item["results"] = [dict(decision=decision, summary=summary, owner_reason="FULL_PLAN_PHASE_REQUIRED")]
    return item


def test_no_trade_is_a_decision_not_workflow_completion_or_owner_fallback():
    no_trade = completed_run()
    deferred = completed_run(
        "deferred", decision="DEFER", summary="Internal simulation owner DEFER: FULL_PLAN_PHASE_REQUIRED"
    )
    deferred["run_status"] = "DEFERRED"
    unknown = completed_run("unknown")
    unknown["results"] = []
    text = module.activity_text([no_trade, deferred, unknown], tuple(CONFIG["instruments"]), "hidden-source")
    assert "主动不交易1轮" in text and "暂缓1轮" in text
    assert "已有初步判断，完整模拟交易方案尚未形成" in text
    assert "分析未完成或结论待核实1轮" in text
    assert "没有符合条件的交易机会" in text
    assert "Internal" not in text and "FULL_PLAN_PHASE_REQUIRED" not in text


def test_research_reason_survives_owner_wrapper_and_no_trade_ignores_plan_fallback():
    item = completed_run(summary="Internal simulation owner DEFER: FULL_PLAN_PHASE_REQUIRED; intent=private-id")
    item["results"][0]["research_summary"] = "NO_ELIGIBLE_CANDIDATE: insufficient after-cost edge and defensible stop"
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "hidden-source")
    assert "主动不交易1轮" in text and "未找到符合条件的交易机会" in text
    assert "完整模拟交易方案尚未形成" not in text
    assert "private-id" not in text and "NO_ELIGIBLE_CANDIDATE" not in text


@pytest.mark.parametrize("failure", ["ValueError", "EXPIRED_OR_NO_SOURCE"])
def test_failure_never_becomes_an_active_no_trade_decision(failure):
    item = completed_run()
    item["results"][0]["failure_code"] = failure
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "主动不交易" not in text and failure not in text
    assert "数据不足或过期" in text if failure == "EXPIRED_OR_NO_SOURCE" else "结论待核实" in text


def test_no_calls_or_failed_workflow_does_not_claim_valid_no_trade():
    no_calls = completed_run()
    no_calls["calls"] = []
    failed = completed_run("failed")
    failed["run_status"] = "FAILED"
    text = module.activity_text([no_calls, failed], tuple(CONFIG["instruments"]), "source")
    assert "主动不交易" not in text and "分析未完成或结论待核实2轮" in text


def test_summary_begins_with_linked_economic_outcome_and_hides_machine_ids():
    item = completed_run("00000000-0000-7636-a58b-971d39e5c4f2")
    item["orders"], item["fills"] = ["order"], ["fill"]
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "main-activity:longhash")
    assert text.splitlines()[1] == "本批分析关联模拟成交1笔、订单1笔。"
    assert "生猪：" in text and "DCE.LH2701" not in text
    assert "11月19日 15:00（北京时间）" in text
    assert item["run_id"] not in text and "longhash" not in text
    assert "空仓" not in text


def test_times_are_sorted_as_instants_and_cross_midnight_dates_are_explicit():
    first = completed_run(at=datetime.fromisoformat("2026-11-19T23:50:00+08:00"))
    second = completed_run("next", at=datetime.fromisoformat("2026-11-19T16:10:00+00:00"), instrument="DCE.I2701")
    text = module.activity_text([second, first], tuple(CONFIG["instruments"]), "source")
    assert "11月19日 23:50—11月20日 00:10（北京时间）" in text
    assert "生猪：" in text and "铁矿石：" in text
    assert "最近11月20日 00:10" in text


def test_unmapped_product_retains_contract_and_latest_reason_is_not_input_order():
    old = completed_run("old", at=NOW - timedelta(minutes=10), instrument="DCE.M2701", summary="旧判断")
    new = completed_run("new", instrument="DCE.M2701", summary="新的判断依据")
    text = module.activity_text([new, old], ("DCE.M2701",), "source")
    assert "DCE.M2701：" in text and "新的判断依据" in text and "旧判断" not in text


def test_technical_reason_is_not_leaked_from_mixed_chinese_summary():
    item = completed_run(summary="原因 ValueError，来源 00000000-0000-7636-a58b-971d39e5c4f2")
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "ValueError" not in text and "00000000" not in text
    assert "本轮分析选择不交易" in text


def test_candidate_with_orders_is_execution_while_unexecuted_candidate_is_pending():
    executed = completed_run("execution", decision="CANDIDATE")
    executed["orders"] = ["order"]
    pending = completed_run("pending", decision="CANDIDATE", summary="English candidate")
    text = module.activity_text([executed, pending], tuple(CONFIG["instruments"]), "source")
    assert "已进入模拟执行1轮" in text and "暂缓1轮" in text
    assert "分析未完成或结论待核实" not in text
    executed["calls"][0].update(status="FAILED", failure_code="ValueError")
    text = module.activity_text([executed], tuple(CONFIG["instruments"]), "source")
    assert "模型异常1轮" in text and "已进入模拟执行" not in text
    assert "关联模拟订单1笔、成交0笔" in text


def test_chinese_reason_with_standalone_uuid_is_not_published():
    item = completed_run(summary="暂无机会，来源 00000000-0000-7636-a58b-971d39e5c4f2")
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "00000000" not in text
    assert "本轮分析选择不交易" in text


def sparse_lh_run():
    item = completed_run()
    item["snapshot"] = dict(
        quote_samples=1,
        quote_window_status="WARMUP",
        quote=dict(bid_price="10035.0", ask_price="10040.0", bid_size="5", ask_size="45"),
        minute_bars=0,
        five_minute_bars=0,
    )
    item["results"][0].update(
        research_summary=(
            "NO_ELIGIBLE_CANDIDATE: NEED_MORE_DATA:quotes. The window contains only one partial-minute sample: "
            "10035 bid for 5 and 10040 ask for 45. That shows ask-heavy displayed size at one instant, "
            "not persistence or a directional edge after costs."
        ),
        data_status="BLOCKED",
        data_gaps=["NEED_MORE_DATA:quotes"],
    )
    return item


def test_real_lh_partial_quote_window_explains_material_and_insufficient_persistence():
    text = module.activity_text([sparse_lh_run()], tuple(CONFIG["instruments"]), "source")
    assert "看了什么：盘口采样1次" in text
    assert "买一10035（5手）／卖一10040（45手）" in text
    assert "1分钟K线0根；5分钟K线0根" in text
    assert "为什么：未找到符合条件的交易机会；只有1次盘口快照" in text
    assert "无法判断挂单差异能否持续或在扣除成本后形成交易机会" in text
    assert "NEED_MORE_DATA" not in text and "partial-minute" not in text


@pytest.mark.parametrize(
    ("summary", "reason"),
    [
        ("NO_ELIGIBLE_CANDIDATE: directional signals remain mixed", "方向信号不一致"),
        (
            "NO_ELIGIBLE_CANDIDATE: insufficient after-cost edge and no defensible stop",
            "扣除手续费和滑点后仍有足够优势",
        ),
        ("DEFER: lacks a structural stop", "尚缺有依据的止损或失效位置"),
        (
            "NO_ELIGIBLE_CANDIDATE: does not establish a cost-adjusted directional thesis with a defensible stop and exit",
            "可覆盖成本的方向判断",
        ),
        (
            "Neither continuation nor reversal has a supported target and invalidation that justify the governed crossing cost and uncertain slippage",
            "可覆盖成本的方向判断",
        ),
    ],
)
def test_recorded_negative_research_findings_are_localized_without_model_calls(summary, reason):
    item = completed_run(decision="DEFER", summary="Internal owner fallback")
    item["results"][0]["research_summary"] = summary
    item["snapshot"] = dict(quote_samples=16, minute_bars=24, five_minute_bars=9)
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert reason in text
    assert "盘口采样16次；1分钟K线24根；5分钟K线9根" in text
    assert "Internal" not in text and "NO_ELIGIBLE_CANDIDATE" not in text
    assert "只有1次盘口快照" not in text


def test_positive_or_unknown_research_does_not_invent_failure_reasons():
    item = completed_run(summary="NO_ELIGIBLE_CANDIDATE: reviewed cost and defensible stop")
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "原判断摘录（未自动翻译）" in text
    assert "reviewed cost and defensible stop" in text
    assert "尚缺有依据的止损" not in text and "尚未证明扣除手续费" not in text


def test_same_category_uses_material_and_reason_from_same_latest_run():
    old = sparse_lh_run()
    old["updated_at"] = (NOW - timedelta(minutes=10)).isoformat()
    new = completed_run("new", summary="不同方向信号尚未一致")
    new["snapshot"] = dict(quote_samples=16, minute_bars=24, five_minute_bars=9)
    text = module.activity_text([old, new], tuple(CONFIG["instruments"]), "source")
    assert "盘口采样16次" in text and "不同方向信号尚未一致" in text
    assert "买一10035" not in text and "只有1次盘口快照" not in text


def test_failed_analysis_labels_snapshot_as_available_material_and_ignores_research_reason():
    item = sparse_lh_run()
    item["calls"][0].update(status="FAILED", failure_code="ValueError")
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "看了什么：当时冻结资料：盘口采样1次" in text
    assert "模型调用或结果校验未通过，分析未完成" in text
    assert "未找到符合条件的交易机会" not in text
    assert "无法判断挂单差异" not in text


def test_malformed_quote_numbers_cannot_escape_numeric_presentation():
    item = sparse_lh_run()
    item["snapshot"]["quote"].update(bid_price="secret-id", ask_size="NaN")
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "secret-id" not in text and "NaN" not in text and "买一" not in text


def test_historical_or_resolved_signal_conflicts_do_not_become_current_reasons():
    for summary in (
        "NO_ELIGIBLE_CANDIDATE: previously observed mixed signals are now aligned; no opportunity selected",
        "NO_ELIGIBLE_CANDIDATE: no opportunity selected. Historical context: signals remain mixed; no defensible stop",
    ):
        item = completed_run(summary=summary)
        text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
        assert "方向信号不一致" not in text and "尚缺有依据的止损" not in text


def test_quote_gap_without_research_judgment_does_not_invent_cost_or_persistence_reason():
    item = sparse_lh_run()
    item["results"][0]["research_summary"] = "NO_ELIGIBLE_CANDIDATE: NEED_MORE_DATA:quotes"
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "只有1次盘口快照，样本不足" in text
    assert "持续" not in text and "成本" not in text


@pytest.mark.parametrize(
    ("finding", "translated"),
    [
        (
            "neither direction has a defensible net-of-cost exit",
            "多空两边都缺少扣除成本后仍合理的退出位置",
        ),
        (
            "Neither direction supports an entry band, a structural stop, and a plausible exit that clears governed costs",
            "多空两边都缺少明确入场区间、有依据的止损和能覆盖交易成本的退出位置",
        ),
        (
            "unchanged quote prices and reversing displayed size do not support a cost-clearing exit and defensible stop in either direction",
            "报价没有变，挂单量的偏向在反转，未找到能覆盖成本的退出位置和有依据的止损",
        ),
    ],
)
def test_exact_recorded_two_direction_findings_are_localized(finding, translated):
    item = completed_run(summary="NO_ELIGIBLE_CANDIDATE: " + finding + ".")
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "为什么：未找到符合条件的交易机会；" + translated in text
    assert "可可靠转述" not in text and finding not in text
    item["results"][0]["summary"] = "NO_ELIGIBLE_CANDIDATE: no opportunity selected. Historical context: " + finding
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert translated not in text


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        (
            "The sampled bid/ask fell from 9965/9970 to 9925/9930, then recovered one tick to 9930/9935. "
            "The pullback and small rebound do not establish either a continuation or reversal with enough room after costs.",
            "未确认扣除成本后仍有空间的延续或反转机会",
        ),
        (
            "A hypothetical long from the 9955 ask to the prior 9965 bid nets about CNY 96 per lot after governed fees "
            "and before slippage, and turns negative with one additional adverse tick per leg. "
            "That historical bid is not a validated exit.",
            "扣手续费后约96元/手，尚未计滑点",
        ),
        (
            "663.5/664.0 quote with 162/847 displayed size does not establish a durable short signal. "
            "The latest completed one-minute trade bar rebounded from 663.0 to close at 664.5, "
            "and four consecutive five-minute bars closed at 664.0.",
            "盘口差异未能确认持续做空信号",
        ),
        (
            "Revisiting the sampled low ask would give a short no gross gain; revisiting the rebound bid would give a long no gross gain.",
            "假设多空退出在扣费前均无价差收益",
        ),
    ],
)
def test_december_first_real_judgments_preserve_substantive_chinese_facts(summary, expected):
    item = completed_run(summary="NO_ELIGIBLE_CANDIDATE: " + summary)
    item["results"][0]["candidate_ready"] = False
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert expected in text
    assert "原判断摘录" not in text and "可可靠转述" not in text
    assert "研究尚未形成可推进的交易候选" in text
    assert "所有者拒绝" not in text
    if "CNY 96" in summary:
        assert "历史买价不能作为已验证的退出位置" in text
        assert "各多承受1跳不利滑点即转为负值" in text
        assert "假设从卖一9955做多、按历史买一9965退出" in text


def test_unfamiliar_current_judgment_survives_with_bounded_sanitized_excerpt():
    item = completed_run(
        summary=(
            "NO_ELIGIBLE_CANDIDATE at 11:10. Current auction geometry needs a longer observation. "
            "Source research:volatile-identity and 00000000-0000-7636-a58b-971d39e5c4f2. "
            "Historical pilot: no defensible stop; prior paper orders were profitable."
        )
    )
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "“Current auction geometry needs a longer observation" in text
    assert "NO_ELIGIBLE_CANDIDATE" not in text
    assert "volatile-identity" not in text and "00000000" not in text
    assert "profitable" not in text and "no defensible stop" not in text
    assert "尚缺有依据的止损" not in text
    assert text.index("未找到符合条件的交易机会") < text.index("原判断摘录")
    assert len(module._analysis_excerpt("unfamiliar " * 100)) <= 241


def test_frozen_path_is_numeric_quote_not_trade_and_primary_bar_window_is_labelled():
    item = completed_run()
    item["snapshot"] = dict(
        quote_samples=16,
        minute_bars=24,
        five_minute_bars=12,
        quote_path=dict(first_bid="9965", first_ask="9970", last_bid="9930", last_ask="9935"),
        minute_path=dict(open="9955", close="9935"),
        five_minute_path=dict(open="9940", close="9930"),
    )
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "9965/9970→9930/9935（报价，非成交）" in text
    assert "1分钟K线窗口首根开盘9955→末根收盘9935" in text
    assert "5分钟K线窗口首根" not in text
    assert "亏损" not in text and "做空" not in text
    item["snapshot"]["quote_path"]["last_bid"] = "NaN"
    assert "首→末" not in module._recorded_material(item, "no_trade")


@pytest.mark.parametrize("samples", [14, 16])
def test_quote_condition_gap_with_many_samples_is_not_total_sample_shortage(samples):
    item = sparse_lh_run()
    item["snapshot"]["quote_samples"] = samples
    item["results"][0]["research_summary"] = "NO_ELIGIBLE_CANDIDATE: NEED_MORE_DATA:quotes"
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "报价窗口未达到本轮策略所需的数据条件" in text
    assert "样本不足" not in text and "只有1次" not in text


def test_stage_distinguishes_real_owner_rejection_from_no_candidate_fallback():
    item = completed_run(decision="DEFER", summary="Internal simulation owner DEFER: FULL_PLAN_PHASE_REQUIRED")
    result = item["results"][0]
    result.update(candidate_ready=False, owner_outcome="DEFER")
    assert "所有者拒绝" not in module._recorded_stage(item, "defer")
    result.update(candidate_ready=True, owner_outcome="REJECTED")
    assert "确定性交易所有者拒绝" in module._recorded_stage(item, "defer")
    result.update(owner_outcome="DEFER")
    item["calls"].append(dict(task_key="arch007:plan_strategy", status="COMPLETED"))
    assert "完整计划阶段记录1次模型调用" in module._recorded_stage(item, "defer")
    item["orders"] = ["linked-order"]
    assert "已记录关联模拟订单" in module._recorded_stage(item, "execution")


def test_resolved_or_historical_explicit_propositions_are_not_current_findings():
    item = completed_run(
        summary=(
            "NO_ELIGIBLE_CANDIDATE: Current auction geometry needs observation. Historical context: "
            "The pullback and rebound do not establish a reversal with enough room after costs."
        )
    )
    assert "未确认扣除成本后" not in module.activity_text([item], tuple(CONFIG["instruments"]), "source")


def test_unknown_no_trade_excerpt_does_not_change_decision_to_defer():
    item = completed_run()
    item["results"][0]["research_summary"] = "Auction geometry needs further observation."
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "为什么：本轮选择不交易；原判断摘录" in text
    assert "暂缓" not in text


def test_batch_candidate_funnel_reports_missing_states_instead_of_zero():
    first, second = completed_run(), completed_run("second")
    first["results"][0]["candidate_ready"] = False
    text = module.activity_text([first, second], tuple(CONFIG["instruments"]), "source")
    assert "已记录可推进候选0轮（另1轮未记录候选状态）" in text
    second["results"][0]["candidate_ready"] = False
    text = module.activity_text([first, second], tuple(CONFIG["instruments"]), "source")
    assert "这批2轮中，0轮形成可推进的候选" in text


NIGHT_FIRST_IRON_REASON = (
    "NO_ELIGIBLE_CANDIDATE. The exact registered DCE.I2701 quote contract is data-sufficient, "
    "but unchanged bid/ask prices and a narrowing displayed bid advantage do not establish "
    "a cost-clearing move in either direction."
)


def night_iron_reason_run():
    # Summary supplied from the real first run; numeric material is a synthetic
    # fixture used only to prove the existing presentation stays intact.
    item = completed_run(instrument="DCE.I2701")
    item["results"][0].update(research_summary=NIGHT_FIRST_IRON_REASON, candidate_ready=False)
    item["snapshot"] = dict(
        quote_samples=2,
        quote=dict(bid_price="660", ask_price="660.5", bid_size="8", ask_size="5"),
        quote_path=dict(first_bid="660", first_ask="660.5", last_bid="660", last_ask="660.5"),
    )
    return item


def test_night_first_iron_recorded_reason_is_chinese_and_attributed_to_original_judgment():
    item = night_iron_reason_run()
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "盘口采样2次" in text and "660/660.5→660/660.5（报价，非成交）" in text
    assert "为什么：未找到符合条件的交易机会；原判断认为：报价未变、买方挂单优势减弱" in text
    assert "尚看不到多空任一方向覆盖成本的空间" in text
    assert "cost-clearing" not in text and "data-sufficient" not in text and "原判断摘录" not in text
    assert "研究尚未形成可推进的交易候选" in text and "所有者拒绝" not in text


@pytest.mark.parametrize(
    "summary",
    [
        "NO_ELIGIBLE_CANDIDATE. Unchanged bid/ask prices need more observation.",
        "NO_ELIGIBLE_CANDIDATE. Current geometry needs observation. Historical context: " + NIGHT_FIRST_IRON_REASON,
        NIGHT_FIRST_IRON_REASON + " However, that earlier judgment was resolved by the latest quote.",
    ],
)
def test_unrecognized_historical_or_resolved_narrowing_reason_keeps_excerpt(summary):
    item = night_iron_reason_run()
    item["results"][0]["research_summary"] = summary
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "原判断摘录（未自动翻译）" in text
    assert "买方挂单优势减弱" not in text and "尚看不到多空任一方向覆盖成本的空间" not in text


def test_night_reason_cannot_override_recorded_data_or_model_failure():
    item = night_iron_reason_run()
    item["results"][0]["data_gaps"] = ["NEED_MORE_DATA:quotes"]
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "报价窗口未达到本轮策略所需的数据条件" in text and "覆盖成本的空间" not in text
    item["results"][0]["failure_code"] = "EXPIRED_OR_NO_SOURCE"
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "当时缺少可用行情或资料" in text and "覆盖成本的空间" not in text
    item["calls"][0].update(status="FAILED", failure_code="ValueError")
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "模型调用或结果校验未通过" in text and "覆盖成本的空间" not in text


IRON_SECOND_BOILERPLATE = (
    "The exact DCE.I2701 current-quote contract has sufficient data for analysis, "
    "but Strategy deferred without a candidate artifact."
)
IRON_SECOND_FINDING = (
    "The retracement has stalled in the sampled quotes, and neither a continuation short nor a rebound long "
    "has a defensible entry band, post-cost exit, or structural stop."
)
NIGHT_SECOND_IRON_REASON = "NO_ELIGIBLE_CANDIDATE. " + IRON_SECOND_BOILERPLATE + " " + IRON_SECOND_FINDING


def test_both_observed_iron_judgments_dry_render_as_attributed_chinese():
    first = night_iron_reason_run()
    second = night_iron_reason_run()
    second["run_id"] = "second-natural-fixture"
    second["updated_at"] = (NOW + timedelta(minutes=10)).isoformat()
    second["results"][0]["research_summary"] = NIGHT_SECOND_IRON_REASON
    text = module.activity_text([second], tuple(CONFIG["instruments"]), "source")
    assert "原判断认为：报价回落后停住，多空均缺少有依据的入场区间、扣除成本后的退出位置和结构止损" in text
    assert "原判断摘录" not in text and "Strategy deferred" not in text
    assert "原判断认为：报价未变、买方挂单优势减弱" in module.activity_text(
        [first], tuple(CONFIG["instruments"]), "source"
    )


@pytest.mark.parametrize(
    "summary",
    [
        "NO_ELIGIBLE_CANDIDATE. " + IRON_SECOND_BOILERPLATE + " Historical context: " + IRON_SECOND_FINDING,
        NIGHT_SECOND_IRON_REASON + " Later, those constraints were resolved.",
        "NO_ELIGIBLE_CANDIDATE. " + IRON_SECOND_BOILERPLATE + " Later, " + IRON_SECOND_FINDING,
        "NO_ELIGIBLE_CANDIDATE. Different present evidence. Historical context: " + IRON_SECOND_FINDING,
        IRON_SECOND_BOILERPLATE + " " + IRON_SECOND_FINDING,
    ],
)
def test_second_finding_is_not_translated_from_historical_later_or_unmarked_text(summary):
    item = night_iron_reason_run()
    item["results"][0]["research_summary"] = summary
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "原判断认为：报价回落后停住" not in text
    assert "原判断摘录（未自动翻译）" in text


def test_exact_known_intro_yields_to_unknown_concrete_current_sentence_only():
    detail = "The observed spread widens as quote depth thins."
    summary = "NO_ELIGIBLE_CANDIDATE. " + IRON_SECOND_BOILERPLATE + " " + detail
    assert module._analysis_excerpt(summary) == detail
    item = night_iron_reason_run()
    item["results"][0]["research_summary"] = summary
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "原判断摘录（未自动翻译）：“" + detail in text
    assert "Strategy deferred" not in text and "原判断认为" not in text
    # Missing detail and later correction must not silently select an earlier claim.
    assert module._analysis_excerpt("NO_ELIGIBLE_CANDIDATE. " + IRON_SECOND_BOILERPLATE) == IRON_SECOND_BOILERPLATE
    unsafe = summary + " Later, that earlier observation was superseded."
    assert module._analysis_excerpt(unsafe).startswith(IRON_SECOND_BOILERPLATE)


def test_second_iron_reason_cannot_override_data_gap_or_model_failure():
    item = night_iron_reason_run()
    item["results"][0]["research_summary"] = NIGHT_SECOND_IRON_REASON
    item["results"][0]["data_gaps"] = ["NEED_MORE_DATA:quotes"]
    assert "报价窗口未达到本轮策略所需的数据条件" in module.activity_text(
        [item], tuple(CONFIG["instruments"]), "source"
    )
    item["calls"][0].update(status="FAILED", failure_code="ValueError")
    text = module.activity_text([item], tuple(CONFIG["instruments"]), "source")
    assert "模型调用或结果校验未通过" in text and "报价回落后停住" not in text


def test_known_intro_never_selects_truncated_or_historical_unknown_detail():
    long_detail = "Current geometry " + ("needs observation " * 25) + "does not support the earlier claim."
    summary = "NO_ELIGIBLE_CANDIDATE. " + IRON_SECOND_BOILERPLATE + " " + long_detail
    assert len(long_detail) > 240
    assert module._analysis_excerpt(summary).startswith(IRON_SECOND_BOILERPLATE)
    for detail in ["Previously, a directional signal was visible.", "Yesterday, a candidate was available."]:
        summary = "NO_ELIGIBLE_CANDIDATE. " + IRON_SECOND_BOILERPLATE + " " + detail
        assert module._analysis_excerpt(summary).startswith(IRON_SECOND_BOILERPLATE)


@pytest.mark.parametrize("summary", [NIGHT_FIRST_IRON_REASON, NIGHT_SECOND_IRON_REASON])
@pytest.mark.parametrize(
    "extra",
    [
        " A current long entry is supported and clears all costs.",
        " A current short candidate has a valid entry band and an economic exit.",
    ],
)
def test_known_short_reason_with_unknown_extra_statement_preserves_excerpt(summary, extra):
    item = night_iron_reason_run()
    item["results"][0]["research_summary"] = summary + extra
    reason = module._recorded_reason(item, "no_trade")
    assert "原判断认为：报价未变、买方挂单优势减弱" not in reason
    assert "原判断认为：报价回落后停住" not in reason
    assert "原判断摘录（未自动翻译）" in reason


def test_daily_recap_waits_until_shanghai_close_and_survives_restart(setup):
    q, runs = setup
    q.now = NOW - timedelta(hours=6)  # 09:00 Shanghai
    runs.append(run("historical"))
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 0
    runs.append(run("today"))
    q.now = NOW + timedelta(minutes=9)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 0
    assert q.state["seen"] == ["historical"]
    q.now += timedelta(minutes=1)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 1
    assert q.state["last_recap_date"] == "2026-11-19"
    assert q.state["last_digest"]["run_ids"] == ["today"]
    runs.append(run("night", at=NOW + timedelta(hours=6)))
    q.now = NOW + timedelta(hours=6)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 0
    q.now = NOW + timedelta(days=1, minutes=9)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 0
    q.now += timedelta(minutes=1)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 1
    assert q.state["last_digest"]["run_ids"] == ["night"]
    assert len(q.messages) == 2


def test_daily_upgrade_preserves_old_hourly_cursor_and_late_commits(setup):
    q, runs = setup
    runs.append(run("old"))
    assert projector(q, bootstrap_since=NOW - timedelta(hours=1)).run_once() == 1
    # Already-sent hourly content must never be replayed by the new policy.
    runs.append(run("new"))
    q.now += timedelta(minutes=10)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 1
    assert q.state["last_digest"]["run_ids"] == ["new"]
    runs.append(run("late-commit", at=NOW - timedelta(days=2)))
    q.now += timedelta(days=1)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 1
    assert q.state["last_digest"]["run_ids"] == ["late-commit"]
    assert set(q.state["seen"]) == {"old", "new", "late-commit"}


def test_daily_no_activity_stays_silent_and_failed_commit_can_retry(setup):
    q, runs = setup
    q.now += timedelta(minutes=10)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 0
    runs.append(run("new"))
    previous = deepcopy(q.state)
    q.fail = True
    with pytest.raises(RuntimeError, match="write failed"):
        projector(q, daily_recap_at=(15, 10)).run_once()
    assert q.state == previous and q.messages == []
    q.fail = False
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: projector(q, daily_recap_at=(15, 10)).run_once(), range(2)))
    assert sorted(results) == [0, 1] and len(q.messages) == 1


@pytest.mark.parametrize("value", [(24, 0), (-1, 10), (15, 60), (True, 10), [15, 10], (15,)])
def test_daily_recap_rejects_invalid_clock(value):
    with pytest.raises(ValueError, match="DAILY_RECAP_LOCAL_HOUR_MINUTE_REQUIRED"):
        projector(None, daily_recap_at=value)


def test_ten_contract_daily_text_is_compact_and_keeps_true_outcomes():
    instruments = tuple(f"DCE.M{2701 + i}" for i in range(10))
    runs = [completed_run(str(i), instrument=instrument) for i, instrument in enumerate(instruments)]
    runs[0]["orders"] = ["order-1"]
    runs[0]["fills"] = ["fill-1"]
    text = module.daily_activity_text(runs, instruments, "hidden-ref")
    assert "模拟订单1笔、成交1笔" in text
    assert "不交易1轮" in text and "hidden-ref" not in text
    assert len(text) < 1200 and len(text.splitlines()) == 15
    assert all(instrument in text for instrument in instruments)


def test_daily_delayed_evening_restart_defers_night_and_reports_rejected_raw_candidate(setup):
    q, runs = setup
    q.now = NOW - timedelta(hours=6)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 0
    daytime = completed_run("rejected", at=NOW)
    daytime["results"][0].update(rule_candidate={"direction": "LONG"}, candidate_ready=False)
    runs.extend([daytime, run("night", at=NOW + timedelta(hours=6))])
    q.now = NOW + timedelta(hours=7)  # service resumes 22:00 Shanghai
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 1
    assert q.state["last_digest"]["run_ids"] == ["rejected"]
    assert "规则触发候选1轮；评审后可推进候选0轮" in q.messages[0].text
    assert "night" not in q.state["seen"]
    q.now = NOW + timedelta(days=1, minutes=10)
    assert projector(q, daily_recap_at=(15, 10)).run_once() == 1
    assert q.state["last_digest"]["run_ids"] == ["night"]


def test_daily_classifies_recorded_rule_checks_without_model_calls():
    no_trade = run("rule")
    no_trade["run_status"] = "COMPLETED"
    no_trade["results"] = [
        dict(
            decision="NO_TRADE",
            candidate_ready=False,
            rule_version="lh-structural-range-reversal/1",
            long_check="NO_CANDIDATE",
            short_check="NO_CANDIDATE",
        )
    ]
    data_gap = deepcopy(no_trade)
    data_gap["run_id"] = "gap"
    data_gap["results"][0].update(
        rule_input_failure="MISSING_COMPLETED_1M_OR_FIVE_5M_BARS", long_check="BLOCKED", short_check="BLOCKED"
    )
    uncertain = deepcopy(no_trade)
    uncertain["run_id"] = "uncertain"
    uncertain["results"][0].update(short_check="BLOCKED")
    text = module.daily_activity_text([no_trade, data_gap, uncertain], ("DCE.LH2701",), "fixture")
    assert "不交易1轮" in text
    assert "资料不足1轮" in text
    assert "结论待核实1轮" in text


def test_daily_recognizes_held_and_untriggered_quote_strategies_without_invented_model_calls():
    sample = run("review", instrument="DCE.I2701")
    sample["run_status"] = "COMPLETED"
    sample["results"] = [
        dict(
            decision="NO_TRADE",
            candidate_ready=False,
            rule_version="arch008-multiframe-bars/1",
            long_check="NO_CANDIDATE",
            short_check="NO_CANDIDATE",
        )
    ]
    cases = [sample]
    for code in (
        "HISTORICAL_SCREEN_NOT_PASSED",
        "INDEPENDENT_REVIEW_REQUIRED",
        "CURRENT_MINUTE_NOT_OBSERVED",
        "ENTRY_SPREAD_OUT_OF_RANGE",
        "INSUFFICIENT_PHASE_TIME",
        "BEFORE_SCREENED_CUTOFF",
    ):
        other = deepcopy(sample)
        other["run_id"] = code
        other["results"][0].update(
            decision="NO_TRADE" if code == "ENTRY_SPREAD_OUT_OF_RANGE" else "DEFER",
            rule_input_failure=code,
            long_check="BLOCKED",
            short_check="BLOCKED",
        )
        cases.append(other)
    text = module.daily_activity_text(cases, ("DCE.I2701",), "fixture")
    assert "策略未获准入2轮" in text and "不交易2轮" in text and "资料不足1轮" in text
    assert "非开仓时段2轮" in text and "其他待核实0轮" in text
    assert module._daily_evaluation_states(cases)["HISTORICAL_SCREEN_NOT_PASSED"] == "held"
    assert module._activity_kind(cases[2]) == "held"
    assert "独立复核" in module._recorded_reason(cases[2], "held")
