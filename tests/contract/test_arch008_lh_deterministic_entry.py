"""Prospective synthetic snapshots; no history replay or provider calls."""

from dataclasses import asdict, replace
from datetime import timedelta

import pytest

from test_arch_003_experts import MemoryJournal, Transport
from test_arch_008_strategy_data_graph import graph
from futures_agent_os.agent_orchestration.arch_experts import ExpertShadowCoordinator
from futures_agent_os.agent_orchestration.lh_deterministic_entry import KEY, VERSION, evaluate
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry


def fixture(tmp_path, *, direction="LONG", transport=None):
    transport = transport or Transport()
    old, data, now, binding = graph(tmp_path, transport)
    binding = {
        **binding,
        "strategy_version": "lh-rule-1",
        "hypothesis_ref": "synthetic:dual-rule",
        "scope": {"instrument": "DCE.LH2701", "decision_scope": "main-lh-i-simulation"},
    }
    data.update(
        instrument="DCE.LH2701",
        decision_scope="main-lh-i-simulation",
        phase_start=(now - timedelta(hours=1)).isoformat(),
        phase_end=(now + timedelta(hours=1)).isoformat(),
        max_quote_age_seconds=30,
    )
    data["research_fields"]["quotes"]["instrument"] = data["instrument"]
    contract = replace(
        old.strategy_data_registry.contracts[0],
        instrument=data["instrument"],
        decision_scope=data["decision_scope"],
        hypothesis_ref=binding["hypothesis_ref"],
        strategy_version=binding["strategy_version"],
    )
    policy = {
        **old.execution_policy,
        KEY: {"version": VERSION, "research_binding": binding},
        "strategy_data_contracts": [asdict(contract)],
    }

    def bar(start, end, high, low):
        return dict(
            start=start.isoformat(),
            end=end.isoformat(),
            open="95",
            close="95",
            high=str(high),
            low=str(low),
            available_at=end.isoformat(),
            published_at=end.isoformat(),
            ingested_at=end.isoformat(),
            phase_start=data["phase_start"],
            phase_end=data["phase_end"],
            manifest_sha256="a" * 64,
            source_ref="synthetic:bars",
        )

    one = bar(now - timedelta(seconds=61), now - timedelta(seconds=1), 100, 90)
    five = [bar(now - timedelta(minutes=5 * (i + 1)), now - timedelta(minutes=5 * i), 150, 50) for i in range(5)]
    data["research_bar_series"] = {
        "60": dict(research_bar_decision_eligible=True, research_bars=[one]),
        "300": dict(research_bar_decision_eligible=True, research_bars=five),
    }
    bid, ask = (101, 102) if direction == "LONG" else (88, 89)
    for duration, series in data["research_bar_series"].items():
        series.update(
            research_bar_coverage=dict(instrument=data["instrument"], duration_seconds=int(duration)),
            research_bar_permitted_uses=["SIMULATION_DECISION"],
            research_bar_source_refs=["synthetic:bars"],
        )
    data["research_bar_primary_duration_seconds"] = 60
    data.update(data["research_bar_series"]["60"])
    for field in ("risk_facts", "portfolio_facts"):
        data[field]["decision_scope"] = data["decision_scope"]
    data["quote_records"] = [
        dict(
            snapshot_sha256="b" * 64,
            event_time=now.isoformat(),
            available_time=now.isoformat(),
            bid_price=str(bid),
            ask_price=str(ask),
            bid_size="5",
            ask_size="5",
        )
    ]
    data["proposal_reference_inputs"] = {
        "governed_simulation": dict(
            calculation_status="AVAILABLE_REFERENCE_ESTIMATE",
            rule_binding=dict(
                instrument=data["instrument"],
                snapshot_sha256="b" * 64,
                rule_sha256="c" * 64,
                parameters=dict(
                    tick_size="1",
                    multiplier="16",
                    fees={key: dict(basis="CNY_PER_LOT", value="1") for key in ("open", "close_today")},
                ),
            ),
        )
    }
    data["risk_facts"].update(available_risk="1000", limits=dict(single_request_cap="1000", max_quantity="1"))
    import json
    from futures_agent_os.agent_orchestration.arch_experts import canonical

    root = json.loads(old.registry.path.read_text())
    root["activation"]["decision_scope"] = data["decision_scope"]
    old.registry.path.write_text(canonical(root))
    owner = ExpertShadowCoordinator(old.registry, transport, None, policy)
    assessment = StrategyDataRegistry.from_policy(policy).assess(binding, data)
    return owner, data, now, assessment, transport


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_both_sides_evaluated_and_exact_current_trigger(direction, tmp_path):
    owner, data, _, assessment, _ = fixture(tmp_path, direction=direction)
    result = evaluate(data, owner.execution_policy, assessment)
    assert [item["direction"] for item in result["evaluations"]] == ["LONG", "SHORT"]
    assert result["candidate"]["direction"] == direction, result
    assert result["candidate"]["quantity"] == "1"
    assert not result["execution_authority"]


@pytest.mark.parametrize("change", ["future_bar", "stale_quote", "missing_bars", "risk", "gap", "data"])
def test_invalid_input_never_yields_candidate(tmp_path, change):
    owner, data, now, assessment, _ = fixture(tmp_path)
    if change == "future_bar":
        data["research_bar_series"]["60"]["research_bars"][0]["published_at"] = (now + timedelta(seconds=1)).isoformat()
    elif change == "stale_quote":
        data["quote_records"][0]["event_time"] = (now - timedelta(seconds=31)).isoformat()
    elif change == "missing_bars":
        del data["research_bar_series"]
    elif change == "risk":
        data["risk_facts"]["available_risk"] = "1"
    elif change == "gap":
        data["quote_records"][0].update(bid_price="105", ask_price="106")
    elif change == "data":
        assessment = {**assessment, "status": "BLOCKED", "gaps": ["missing"]}
    result = evaluate(data, owner.execution_policy, assessment)
    assert result["candidate"] is None
    assert len(result["evaluations"]) == 2


def test_trigger_goes_to_model_reviews_without_main_or_strategy_veto(tmp_path):
    transport = Transport(
        change={"main_select": {"decision": "NO_TRADE", "roles": []}, "strategy": {"decision": "NO_TRADE"}}
    )
    owner, data, now, _, transport = fixture(tmp_path, transport=transport)
    # Fixture owner facts are intentionally read-only and must retain valid source shape.
    result = owner.run(data, now, MemoryJournal(), "lh-trigger")
    assert "main_select" not in transport.calls and "strategy" not in transport.calls
    assert "pre_trade_critic" in transport.calls, result
    assert result["traces"]["strategy"]["implementation_kind"] == "DETERMINISTIC_LH_ENTRY"
    assert result["deterministic_entry"]["candidate"]["direction"] == "LONG"


def test_nontrigger_round_records_both_sides_without_model_call(tmp_path):
    owner, data, now, _, transport = fixture(tmp_path)
    data["quote_records"][0].update(bid_price="95", ask_price="96")
    result = owner.run(data, now, MemoryJournal(), "lh-watch")
    assert not transport.calls
    assert len(result["deterministic_entry"]["evaluations"]) == 2
    assert not result["candidate_ready"]


def test_positive_chain_and_replay_are_ready_after_all_mandatory_reviews(tmp_path):
    owner, data, now, _, transport = fixture(tmp_path)
    journal = MemoryJournal()
    result = owner.run(data, now, journal, "lh-ready")
    assert result["candidate_ready"], result
    assert set(transport.calls) == {"pre_trade_critic", "portfolio", "risk_analyst", "main_synthesize"}
    calls = len(transport.calls)
    assert owner.run(data, now, journal, "lh-ready")["candidate_ready"]
    assert len(transport.calls) == calls


@pytest.mark.parametrize("opinion", [{"decision": "NO_TRADE"}, {"severity": "HIGH"}, {"critic_verdict": "REJECT"}])
def test_mandatory_model_critic_still_vetoes(tmp_path, opinion):
    owner, data, now, _, _ = fixture(tmp_path, transport=Transport(change={"pre_trade_critic": opinion}))
    assert not owner.run(data, now, MemoryJournal(), "lh-veto")["candidate_ready"]


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_one_tick_continuation_is_reviewable_but_excessive_chase_is_not(tmp_path, direction):
    owner, data, _, assessment, _ = fixture(tmp_path, direction=direction)
    quote = data["quote_records"][0]
    step = 1 if direction == "LONG" else -1
    for key in ("bid_price", "ask_price"):
        quote[key] = str(int(quote[key]) + step)
    assert evaluate(data, owner.execution_policy, assessment)["candidate"]["direction"] == direction
    for key in ("bid_price", "ask_price"):
        quote[key] = str(int(quote[key]) + step)
    assert evaluate(data, owner.execution_policy, assessment)["candidate"] is None


@pytest.mark.parametrize("mutation", ["gap", "duplicate", "duration", "instrument", "source", "wide_spread"])
def test_bad_bar_scope_cadence_or_wide_spread_block(tmp_path, mutation):
    owner, data, _, assessment, _ = fixture(tmp_path)
    series = data["research_bar_series"]["300"]
    if mutation == "gap":
        series["research_bars"].pop(2)
    elif mutation == "duplicate":
        series["research_bars"].append(dict(series["research_bars"][0]))
    elif mutation == "duration":
        series["research_bar_coverage"]["duration_seconds"] = 60
    elif mutation == "instrument":
        series["research_bar_coverage"]["instrument"] = "DCE.I2701"
    elif mutation == "source":
        series["research_bar_source_refs"] = []
    else:
        data["quote_records"][0]["ask_price"] = "104"
    assert evaluate(data, owner.execution_policy, assessment)["candidate"] is None


def test_synthesis_alone_records_closed_trade_review_consumption(tmp_path):
    from test_maint004_trade_review_context import snapshot as reviewed_snapshot

    owner, data, now, _, _ = fixture(tmp_path)
    review = reviewed_snapshot()["trade_review_inputs"][0]
    review.update(
        account_id=data["account_id"],
        decision_scope=data["decision_scope"],
        recorded_at=(now - timedelta(seconds=1)).isoformat(),
    )
    data["trade_review_inputs"] = [review]
    result = owner.run(data, now, MemoryJournal(), "lh-closed-review")
    assert result["candidate_ready"], result
    assert set(result["trade_review_consumption"]) == {"main_synthesize"}
    assert result["usage"]["new_provider_turns"] == 4


def test_old_gap_outside_used_suffix_does_not_disable_candidate(tmp_path):
    owner, data, now, assessment, _ = fixture(tmp_path)
    series = data["research_bar_series"]["300"]
    from copy import deepcopy

    old = deepcopy(series["research_bars"][-1])
    old.update(start=(now - timedelta(minutes=40)).isoformat(), end=(now - timedelta(minutes=35)).isoformat())
    series["research_bars"].append(old)
    assert evaluate(data, owner.execution_policy, assessment)["candidate"]["direction"] == "LONG"


def test_chinese_brief_projects_book_trigger_and_actual_blockers(tmp_path):
    from futures_agent_os.agent_orchestration.lh_deterministic_entry import chinese_summary

    owner, data, _, assessment, _ = fixture(tmp_path)
    data["quote_records"][0].update(bid_price="95", ask_price="96")
    result = evaluate(data, owner.execution_policy, assessment)
    summary = chinese_summary(data, result)
    assert "买一95／卖一96" in summary
    assert "做多触发位101：尚未到触发位" in summary
    assert "做空触发位89：尚未到触发位" in summary
    assert "通过" not in summary and "LONG" not in summary and "NO_CANDIDATE" not in summary
    del data["research_bar_series"]
    result = evaluate(data, owner.execution_policy, assessment)
    summary = chinese_summary(data, result)
    assert "实际缺失字段：一分钟和五分钟K线序列" in summary
    assert "触发位无法计算" in summary and "尚未到触发位" not in summary


@pytest.mark.parametrize(
    "opinion,expected", [(None, "模型初步评审通过"), ({"critic_verdict": "REJECT"}, "交易前质疑未通过")]
)
def test_chinese_brief_reports_actual_review_outcome(tmp_path, opinion, expected):
    owner, data, now, _, _ = fixture(
        tmp_path, transport=Transport(change={"pre_trade_critic": opinion} if opinion else {})
    )
    result = owner.run(data, now, MemoryJournal(), "lh-chinese-review")
    assert "做多触发位101：已触发" in result["summary"]
    assert expected in result["summary"]
    assert "LONG" not in result["summary"]


def test_chinese_brief_reports_observed_flow_failure_without_invented_reason(tmp_path):
    from futures_agent_os.agent_orchestration.lh_deterministic_entry import chinese_summary

    owner, data, _, assessment, _ = fixture(tmp_path)
    evaluation = evaluate(data, owner.execution_policy, assessment)
    summary = chinese_summary(data, evaluation, {"candidate_ready": False, "failure_code": "GRAPH_DEADLINE"})
    assert "初步评审流程失败（GRAPH_DEADLINE）" in summary
    assert "风险评审未通过" not in summary


def test_empty_current_book_records_both_checks_even_with_qualified_research_window(tmp_path):
    owner, data, now, _, transport = fixture(tmp_path)
    data["quote_records"] = []
    result = owner.run(data, now, MemoryJournal(), "lh-empty-book")
    check = result["deterministic_entry"]
    assert check["missing_field"] == "quote_records"
    assert [row["status"] for row in check["evaluations"]] == ["BLOCKED", "BLOCKED"]
    assert not result["candidate_ready"] and not transport.calls


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_strategy_thesis_describes_quote_threshold_without_close_confirmation(tmp_path, direction):
    owner, data, now, _, _ = fixture(tmp_path, direction=direction)
    result = owner.run(data, now, MemoryJournal(), "lh-quote-thesis")
    signal = result["deterministic_entry"]["candidate"]
    assert signal["direction"] == direction
    # The completed candle closes inside its range; the current quote triggers outside it.
    assert float(signal["last_bar"]["low"]) < float(signal["last_bar"]["close"]) < float(signal["last_bar"]["high"])
    thesis = result["traces"]["strategy"]["output"]["strategy_intent"]["thesis"]
    assert "LONG bid >= latest available completed 1m high + 1 tick" in thesis
    assert "SHORT ask <= latest available completed 1m low - 1 tick" in thesis
    assert "No 1m close confirmation is required" in thesis
    assert "high for LONG or low for SHORT" in thesis
    assert "completed 5m range in this continuous phase" in thesis
    assert "Completed 1m breakout" not in thesis
