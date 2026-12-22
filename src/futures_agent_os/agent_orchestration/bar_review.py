"""Opt-in historical screen and point-in-time adapter for multi-timeframe proposals.

Only installed, exact simulation contracts can enter review. Missing or held
entries never fall through to the model selector or the legacy LH strategy.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from datetime import date, timedelta
from typing import Any, Mapping

from . import lh_deterministic_entry as legacy
from . import bar_inputs, bar_screen
from .arch_shadow import digest
from .bar_candidate import ARMS, PULLBACK, MINUTES, HORIZON, VERSION, Economics, blocked, propose
from .research_model_view import TEN_SIMULATION_POLICY_SCOPE
from .simulation_review_facts import DIRECT_INSTRUMENTS
from .strategy_data_requirements import (
    STRICT_LATEST_SUFFIX,
    DataRequirement,
    StrategyDataContract,
    StrategyDataRegistry,
    _quote_suffix_facts,
    _sufficient,
)
from .universe_authority import INSTRUMENTS

KEY = "bar_candidate_review"
KIND = "DETERMINISTIC_BAR_ENTRY"
LEGACY_KIND = "DETERMINISTIC_LH_ENTRY"
SCOPE = "main-lh-i-simulation"
REQUIREMENT = DataRequirement("quotes", 60, 1, 30)
OHLCV = DataRequirement("ohlcv", 60, MINUTES, 60)
OBSERVATION_SECONDS = 3
SOURCE = "qualified_ram_q4_bid_ask_quotes"
PURPOSE = "CURRENT_SIMULATION_PROPOSAL_ANALYSIS_ONLY"
LABELS = {PULLBACK: "回调恢复", ARMS[1]: "区间突破"}


def _base_valid(policy):
    return (
        policy.get("scope") == TEN_SIMULATION_POLICY_SCOPE
        and policy.get("registered") is True
        and policy.get("execution_authority") is False
        and policy.get("mode") == "DETERMINISTIC"
        and type(policy.get("version")) is int
        and policy["version"] == 1
        and bool(policy.get("policy_ref"))
    )


def _contract(instrument, strategy_ref, arm, reference):
    return StrategyDataContract(
        strategy_ref=strategy_ref,
        strategy_version=VERSION,
        horizon="intraday",
        instrument=instrument,
        decision_scope=SCOPE,
        requirements=(OHLCV, REQUIREMENT),
        requires_regime=False,
        requires_research=False,
        qualification_ref=reference,
        hypothesis_ref=f"arch008:{arm.lower()}/1",
        source=SOURCE,
        purpose=PURPOSE,
    )


def prepare_policy(base, screens, costs, *, evidence_ref: str, approvals: Mapping[str, str]) -> dict[str, Any]:
    """Prepare a detached policy. A statistical pass by itself never approves a contract."""
    universe = set(INSTRUMENTS)
    if (
        not _base_valid(base)
        or not evidence_ref.strip()
        or set(screens) != universe
        or set(costs) != universe
        or not set(approvals) <= universe
        or set(base.get("direct_strategy_instruments", [])) != DIRECT_INSTRUMENTS
        or {item["instrument"] for item in base["strategy_data_contracts"]} != universe
    ):
        raise ValueError("EXACT_SIMULATION_REVIEW_SCOPE_REQUIRED")
    entries = {}
    contracts = []
    for instrument in INSTRUMENTS:
        refs = {
            item["strategy_ref"]
            for item in base["strategy_data_contracts"]
            if item["instrument"] == instrument and item["decision_scope"] == SCOPE
        }
        score = screens[instrument]
        spec = costs[instrument]
        passed = score["status"] == "RESEARCH_PASS"
        review = approvals.get(instrument)
        if (
            len(refs) != 1
            or score["arm"] not in ARMS
            or score["status"] not in ("HOLD", "RESEARCH_PASS")
            or not isinstance(score["reasons"], list)
            or passed == bool(score["reasons"])
            or passed
            and not bar_screen.qualifies(score["history"], instrument, score["arm"])
            or (instrument in approvals and (not passed or not isinstance(review, str) or not review.strip()))
            or spec["name"] != instrument
            or legacy._decimal(spec["cap"]) <= 0
        ):
            raise ValueError("INVALID_INSTRUMENT_REVIEW")
        Economics.from_parameters(spec["parameters"])
        contract = _contract(instrument, refs.pop(), score["arm"], evidence_ref + "#" + instrument)
        contracts.append(asdict(contract))
        entries[instrument] = dict(
            strategy=score["arm"],
            research_binding=contract.binding,
            screen=score["status"],
            reasons=list(score["reasons"]),
            screen_ref=contract.qualification_ref,
            history=deepcopy(score["history"]),
            independent_review_ref=review,
            parameters=deepcopy(spec["parameters"]),
            cap=spec["cap"],
        )
    policy = {
        k: deepcopy(base[k])
        for k in (
            "mode",
            "registered",
            "version",
            "scope",
            "execution_authority",
            "direct_strategy_instruments",
            "review_budget_mode",
        )
        if k in base
    }
    policy.update(
        strategy_data_contracts=contracts,
        policy_ref=VERSION,
        quote_window_boundary_mode=STRICT_LATEST_SUFFIX,
        **{KEY: dict(version=VERSION, instruments=entries)},
    )
    StrategyDataRegistry.from_policy(policy)
    return policy


def enabled(policy):
    return (
        KEY in policy
        or policy.get("policy_ref") == VERSION
        or any(
            isinstance(item, dict) and item.get("strategy_version") == VERSION
            for item in policy.get("strategy_data_contracts", [])
        )
    )


def configured(snapshot, policy):
    return enabled(policy) or legacy.configured(snapshot, policy)


def binding(snapshot, policy):
    if not enabled(policy):
        return policy[legacy.KEY]["research_binding"]
    # Resolve from the registered contract, never from a requested or model-supplied hypothesis.
    contracts = [
        c
        for c in StrategyDataRegistry.from_policy(policy).contracts
        if c.instrument == snapshot.get("instrument") and c.decision_scope == SCOPE
    ]
    return contracts[0].binding if len(contracts) == 1 else None


def from_snapshot(snapshot, arm, spec, assessment):
    """Evaluate research economics only. Call evaluate for the independent release gates."""
    if assessment.get("status") != "DATA_SUFFICIENT" or assessment.get("gaps") != []:
        raise ValueError("STRATEGY_DATA_REQUIREMENTS_UNSATISFIED")
    at = legacy._dt(snapshot["snapshot_at"])
    start = legacy._dt(snapshot["phase_start"])
    # The longest screened continuous phase is 21:00–23:00. AU/CU also
    # have later session quotes. They must not extend the tested horizon.
    end = min(legacy._dt(snapshot["phase_end"]), start + timedelta(hours=2))
    if not start <= at < end:
        raise ValueError("OUTSIDE_SCREENED_PHASE")
    if (at - start) // timedelta(minutes=1) % 10 or at - start < timedelta(minutes=MINUTES):
        raise ValueError("OFF_SCREENED_MINUTE")
    if at.replace(second=0, microsecond=0) + HORIZON >= end:
        raise ValueError("INSUFFICIENT_PHASE_TIME")
    records = snapshot["research_quote_window"]["records"]
    if not isinstance(records, list) or not _sufficient(
        _quote_suffix_facts(snapshot, REQUIREMENT, records), REQUIREMENT, snapshot
    ):
        raise ValueError("UNQUALIFIED_MINUTE_SUFFIX")
    suffix = records[-1:]
    for row in suffix:
        event, available, sampled = map(legacy._dt, (row["event_time"], row["available_time"], row["sample_minute"]))
        if (
            row.get("source_ref") != "tqsdk:quote:v1"
            or not sampled <= event < sampled + timedelta(minutes=1)
            or not event <= available <= at
        ):
            raise ValueError("INVALID_QUOTE_SOURCE_OR_CLOCK")
    current = snapshot["quote_records"][0]
    if any(
        current[k] != suffix[-1][k]
        for k in (
            "snapshot_sha256",
            "observation_sha256",
            "event_time",
            "available_time",
            "as_of",
            "source_ref",
            "bid_price",
            "ask_price",
            "bid_size",
            "ask_size",
        )
    ):
        raise ValueError("LATEST_QUOTE_MISMATCH")
    age = (at - legacy._dt(current["event_time"])).total_seconds()
    if not 0 <= age <= min(30, snapshot["max_quote_age_seconds"]):
        raise ValueError("STALE_OR_FUTURE_QUOTE")
    if legacy._dt(suffix[-1]["sample_minute"]) != at.replace(second=0, microsecond=0):
        raise ValueError("CURRENT_MINUTE_NOT_OBSERVED")
    governed = snapshot["proposal_reference_inputs"]["governed_simulation"]
    if governed["calculation_status"] != "AVAILABLE_REFERENCE_ESTIMATE":
        raise ValueError("NO_GOVERNED_COST")
    rule = governed["rule_binding"]
    if (
        rule["instrument"] != snapshot["instrument"]
        or rule["snapshot_sha256"] != current["snapshot_sha256"]
        or not isinstance(rule["rule_sha256"], str)
        or len(rule["rule_sha256"]) != 64
    ):
        raise ValueError("QUOTE_RULE_BINDING_MISMATCH")
    costs = Economics.from_parameters(rule["parameters"])
    if costs != Economics.from_parameters(spec["parameters"]):
        raise ValueError("HISTORICAL_COST_MISMATCH")
    risk = snapshot["risk_facts"]
    if legacy._decimal(risk["limits"]["max_quantity"]) < 1:
        raise ValueError("NO_ONE_LOT_CAPACITY")
    cap = min(legacy._decimal(v) for v in (risk["available_risk"], risk["limits"]["single_request_cap"], spec["cap"]))
    minutes, prior = bar_inputs.inputs(snapshot, costs.tick)
    # The book is only the immediate simulation execution guard. All direction,
    # price, stop, target and expiry terms come from final bars.
    scan = propose(arm, minutes, prior, costs, cap, at, start, end, rule["rule_sha256"])
    bid, ask, bsize, asize = (legacy._decimal(current[k]) for k in ("bid_price", "ask_price", "bid_size", "ask_size"))
    if min(bsize, asize) < 1 or bid % costs.tick or ask % costs.tick:
        return blocked("INVALID_OR_MISSING_LEVEL_ONE_BOOK", at.isoformat(), arm)
    if not costs.tick <= ask - bid <= 2 * costs.tick:
        return blocked("ENTRY_SPREAD_OUT_OF_RANGE", at.isoformat(), arm)
    if signal := scan["candidate"]:
        side = bid if signal["direction"] == "LONG" else ask
        low, high = sorted(legacy._decimal(signal[k]) for k in ("stop", "target"))
        if not low < side < high:
            return blocked("BARRIER_ALREADY_REACHED", at.isoformat(), arm)
    return scan


def evaluate(snapshot, policy, assessment):
    if not enabled(policy):
        return legacy.evaluate(snapshot, policy, assessment)
    arm = None
    try:
        i = snapshot["instrument"]
        config = policy[KEY]
        if (
            not _base_valid(policy)
            or policy["policy_ref"] != VERSION
            or policy.get("quote_window_boundary_mode") != STRICT_LATEST_SUFFIX
            or config["version"] != VERSION
            or snapshot["decision_scope"] != SCOPE
            or i not in INSTRUMENTS
            or legacy.KEY in policy
        ):
            raise ValueError("DETERMINISTIC_ENTRY_SCOPE_MISMATCH")
        item = config["instruments"][i]
        arm = item["strategy"]
        expected = _contract(i, item["research_binding"]["strategy_ref"], arm, item["screen_ref"])
        if (
            arm not in ARMS
            or binding(snapshot, policy) != expected.binding
            or expected.binding != item["research_binding"]
            or expected.binding != assessment.get("binding")
            or assessment.get("contract_sha256") != digest(asdict(expected))
        ):
            raise ValueError("DETERMINISTIC_BINDING_MISMATCH")
        if (
            item["screen"] != "RESEARCH_PASS"
            or item["reasons"] != []
            or not bar_screen.qualifies(item["history"], i, arm)
            or date.fromisoformat(item["history"]["through"]) >= date.fromisoformat(snapshot["trading_date"])
        ):
            raise ValueError("HISTORICAL_SCREEN_NOT_PASSED")
        ref = item["independent_review_ref"]
        if not isinstance(ref, str) or not ref.strip():
            raise ValueError("INDEPENDENT_REVIEW_REQUIRED")
        if legacy._dt(snapshot["snapshot_at"]).second < OBSERVATION_SECONDS:
            raise ValueError("BEFORE_SCREENED_CUTOFF")
        scan = from_snapshot(snapshot, arm, item, assessment)
        if scan["candidate"]:
            scan["candidate"]["historical_evidence"] = deepcopy(item["history"])
        return scan
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, ArithmeticError, OverflowError) as exc:
        code = (
            str(exc)
            if isinstance(exc, ValueError) and str(exc).isidentifier() and str(exc).isupper()
            else "INVALID_QUOTE_REVIEW_INPUT"
        )
        return blocked(code, snapshot.get("snapshot_at"), arm if isinstance(arm, str) else None)


def policy_header(policy):
    """Keep all contracts in the journal. A reviewer sees only scope and authority."""
    return {
        key: policy[key]
        for key in (
            "mode",
            "scope",
            "version",
            "policy_ref",
            "registered",
            "execution_authority",
            "implementation_kind",
            "advisor_skipped",
            "qualification_scope",
        )
    }


def projection(signal):
    """One proposal for reviewers. Exclude the book, raw trigger and opposite evaluation."""
    return {
        **{
            key: signal[key]
            for key in (
                "strategy",
                "direction",
                "entry_lower",
                "entry_upper",
                "quantity",
                "stop",
                "target",
                "expires_at",
                "exit_deadline",
                "estimated_stressed_stop_loss_cny",
                "estimated_stressed_target_net_cny",
                "range_ticks",
                "frames",
                "sample_count",
                "rule_sha256",
                "historical_evidence",
            )
        },
        "can_change_economics": False,
        "execution_authority": False,
        "basis": "One-lot proposed band. Worst edge plus one adverse tick per leg and open/close-today fees. Estimates do not cap gaps.",
        "decision_scope": "Review only. Accept, defer or reject this identical proposal. No alternate trade.",
    }


def thesis(arm):
    pattern = "resumed after a 5m pullback" if arm == PULLBACK else "broke the prior two 5m extremes"
    return (
        "Two or more of the closed weekly, daily and 15m bars agree. Price "
        + pattern
        + " with 1m confirmation. Stop beyond the last 5m extreme, target twice the stop distance."
    )


def chinese_summary(snapshot, evaluation, outcome=None):
    if evaluation.get("version") != VERSION:
        return legacy.chinese_summary(snapshot, evaluation, outcome)
    label = LABELS.get(evaluation.get("strategy"), "确定性候选")
    signal = evaluation["candidate"]
    if signal is None:
        reasons = {
            "HISTORICAL_SCREEN_NOT_PASSED": "该合约未通过历史验证",
            "INDEPENDENT_REVIEW_REQUIRED": "待独立复核",
            "STRATEGY_DATA_REQUIREMENTS_UNSATISFIED": "收盘分钟线或当前盘口未就绪",
            "FINAL_MINUTE_BARS_REQUIRED": "缺少已收盘的一分钟线",
            "PRIOR_DAILY_BARS_REQUIRED": "缺少已收盘的交易日线",
            "INCOMPLETE_PRIOR_TRADING_DAYS": "交易日线不连续或尚不能确认前一交易日",
            "INCOMPLETE_WEEK": "缺少完整的上一交易周",
            "BAR_NOT_VISIBLE_OR_UNBOUND": "观察时点尚无已发布的合格 K 线",
            "BAR_SOURCE_SCOPE_MISMATCH": "K 线来源、合约或使用范围不符",
            "NO_TRADED_VOLUME": "用于确认的 K 线缺乏成交量",
            "BARRIER_ALREADY_REACHED": "盘口已触及候选保护位或目标",
            "LATEST_QUOTE_MISMATCH": "当前盘口与分钟窗口末条不一致",
            "CURRENT_MINUTE_NOT_OBSERVED": "当前分钟尚无合格盘口",
            "BEFORE_SCREENED_CUTOFF": "本分钟尚未到达策略观察时点",
            "OFF_SCREENED_MINUTE": "本轮已错过策略观察分钟",
            "OUTSIDE_SCREENED_PHASE": "不在策略验证时段",
            "INSUFFICIENT_PHASE_TIME": "本时段剩余时间不足",
            "HISTORICAL_COST_MISMATCH": "当前费用或合约参数与验证时不同",
            "ENTRY_SPREAD_OUT_OF_RANGE": "价差超出策略范围",
            "INVALID_OR_MISSING_LEVEL_ONE_BOOK": "连续盘口不完整或价格不合规",
            None: "多空条件均未满足",
        }
        return (
            label + "，" + reasons.get(evaluation.get("input_failure"), "本轮策略输入未通过核验") + "，未发起模型评审"
        )
    status = (
        "等待模型评审" if outcome is None else ("候选通过初审" if outcome.get("candidate_ready") else "本轮未通过初审")
    )
    return (
        label
        + ("做多" if signal["direction"] == "LONG" else "做空")
        + "一手，止损情景损失"
        + signal["estimated_stressed_stop_loss_cny"]
        + " 元，目标情景净额"
        + signal["estimated_stressed_target_net_cny"]
        + " 元，"
        + status
    )
