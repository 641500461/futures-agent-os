"""Versioned LH simulation proposal rules. No model, order or owner authority."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Mapping

VERSION = "lh-structural-range-reversal/1"
KEY = "lh_deterministic_entry"


def configured(snapshot: Mapping[str, Any], policy: Mapping[str, Any]) -> bool:
    return (
        snapshot.get("instrument") == "DCE.LH2701"
        and snapshot.get("decision_scope") == "main-lh-i-simulation"
        and KEY in policy
    )


def _dt(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("NAIVE_SOURCE_TIME")
    return result


def _decimal(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("NONFINITE_SOURCE_NUMBER")
    return result


def _bars(snapshot, duration):
    series = snapshot["research_bar_series"][str(duration)]
    if series["research_bar_decision_eligible"] is not True:
        return []
    coverage = series["research_bar_coverage"]
    if (
        coverage["instrument"] != snapshot["instrument"]
        or coverage["duration_seconds"] != duration
        or "SIMULATION_DECISION" not in series["research_bar_permitted_uses"]
    ):
        raise ValueError("BAR_SOURCE_SCOPE_MISMATCH")
    cutoff, start, end = map(_dt, (snapshot["snapshot_at"], snapshot["phase_start"], snapshot["phase_end"]))
    result = []
    for bar in series["research_bars"]:
        if not start <= _dt(bar["start"]) < _dt(bar["end"]) <= min(cutoff, end):
            continue
        if any(_dt(bar[key]) > cutoff for key in ("available_at", "ingested_at", "published_at")):
            continue
        if any(bar[key] != snapshot[key] for key in ("phase_start", "phase_end")):
            continue
        if (
            (_dt(bar["end"]) - _dt(bar["start"])).total_seconds() != duration
            or bar["source_ref"] not in series["research_bar_source_refs"]
            or not bar["manifest_sha256"]
        ):
            raise ValueError("BAR_SOURCE_OR_DURATION_INVALID")
        open_, high, low, close = (_decimal(bar[key]) for key in ("open", "high", "low", "close"))
        if 0 < low <= min(open_, close) <= max(open_, close) <= high:
            result.append(bar)
    result.sort(key=lambda bar: bar["end"])
    suffix_start = len(result) - 1
    for index in range(len(result) - 1, 0, -1):
        previous_end, current_start = _dt(result[index - 1]["end"]), _dt(result[index]["start"])
        if previous_end > current_start:
            raise ValueError("BAR_DUPLICATE_OR_OVERLAP")
        if previous_end < current_start:
            break
        suffix_start = index - 1
        if duration == 60:
            break
    return result[max(0, suffix_start) :]


def _fee(spec, price, multiplier):
    if spec["basis"] not in {"NOTIONAL_RATE", "CNY_PER_LOT"}:
        raise ValueError("UNSUPPORTED_FEE_BASIS")
    rate = _decimal(spec["value"])
    if rate < 0:
        raise ValueError("NEGATIVE_FEE")
    return rate * (price * multiplier if spec["basis"] == "NOTIONAL_RATE" else 1)


def evaluate(snapshot: Mapping[str, Any], policy: Mapping[str, Any], assessment: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate both directions on the frozen round; a trigger is a proposal only.

    The fixed one tick buffer/stop and one adverse tick per leg stress remain
    explicit. No past rejected watch is promoted, and missing bars stay missing.
    """
    result: dict[str, Any] = dict(
        version=VERSION,
        snapshot_at=snapshot.get("snapshot_at"),
        execution_authority=False,
        evaluations=[dict(direction=side, status="BLOCKED", blockers=[]) for side in ("LONG", "SHORT")],
    )
    try:
        if not configured(snapshot, policy):
            raise ValueError("DETERMINISTIC_ENTRY_SCOPE_MISMATCH")
        config = policy[KEY]
        if config["version"] != VERSION or config["research_binding"] != assessment.get("binding"):
            raise ValueError("DETERMINISTIC_BINDING_MISMATCH")
        if assessment.get("status") != "DATA_SUFFICIENT" or assessment.get("gaps"):
            raise ValueError("STRATEGY_DATA_REQUIREMENTS_UNSATISFIED")
        one, five = _bars(snapshot, 60), _bars(snapshot, 300)
        if not one or len(five) < 5:
            raise ValueError("MISSING_COMPLETED_1M_OR_FIVE_5M_BARS")
        cutoff = _dt(snapshot["snapshot_at"])
        if (cutoff - _dt(one[-1]["end"])).total_seconds() > 120 or (
            cutoff - _dt(five[-1]["end"])
        ).total_seconds() > 360:
            raise ValueError("STALE_COMPLETED_BAR")
        governed = snapshot["proposal_reference_inputs"]["governed_simulation"]
        if governed["calculation_status"] != "AVAILABLE_REFERENCE_ESTIMATE":
            raise ValueError("NO_GOVERNED_COST")
        quotes = snapshot.get("quote_records")
        if not isinstance(quotes, list) or not quotes:
            raise KeyError("quote_records")
        binding, quote = governed["rule_binding"], quotes[0]
        if binding["instrument"] != snapshot["instrument"] or binding["snapshot_sha256"] != quote["snapshot_sha256"]:
            raise ValueError("QUOTE_RULE_BINDING_MISMATCH")
        age = (cutoff - _dt(quote["event_time"])).total_seconds()
        if not 0 <= age <= snapshot["max_quote_age_seconds"] or _dt(quote["available_time"]) > cutoff:
            raise ValueError("STALE_OR_FUTURE_QUOTE")
        p = binding["parameters"]
        tick, mult = _decimal(p["tick_size"]), _decimal(p["multiplier"])
        bid, ask = _decimal(quote["bid_price"]), _decimal(quote["ask_price"])
        if (
            not tick > 0
            or not mult > 0
            or not ask >= bid > 0
            or min(_decimal(quote["bid_size"]), _decimal(quote["ask_size"])) < 1
        ):
            raise ValueError("INVALID_QUOTE_OR_RULE")
        if (
            any(_decimal(bar[key]) % tick for bar in one[-1:] + five[-12:] for key in ("open", "high", "low", "close"))
            or bid % tick
            or ask % tick
        ):
            raise ValueError("NON_TICK_PRICE")
        if ask - bid > 2 * tick:
            raise ValueError("SPREAD_EXCEEDS_TWO_TICKS")
        risk = snapshot["risk_facts"]
        cap = min(_decimal(risk["available_risk"]), _decimal(risk["limits"]["single_request_cap"]))
        if _decimal(risk["limits"]["max_quantity"]) < 1:
            raise ValueError("NO_ONE_LOT_CAPACITY")
        expiry = min(cutoff + timedelta(minutes=5), _dt(snapshot["phase_end"]))
        if expiry <= cutoff:
            raise ValueError("PHASE_ENDED")
        for item in result["evaluations"]:
            long = item["direction"] == "LONG"
            sign = Decimal(1 if long else -1)
            trigger = _decimal(one[-1]["high" if long else "low"]) + sign * tick
            stop = _decimal(one[-1]["low" if long else "high"]) - sign * tick
            target = (max if long else min)(_decimal(b["high" if long else "low"]) for b in five[-12:])
            limit = trigger + sign * (ask - bid + tick)
            entry = ask if long else bid

            def net(exit_price):
                stressed_entry, stressed_exit = limit + sign * tick, exit_price - sign * tick
                return (
                    sign * (stressed_exit - stressed_entry) * mult
                    - _fee(p["fees"]["open"], stressed_entry, mult)
                    - _fee(p["fees"]["close_today"], stressed_exit, mult)
                )

            loss, reward = -net(stop), net(target)
            blockers = item["blockers"]
            crossed = bid >= trigger if long else ask <= trigger
            if not crossed:
                blockers.append("TRIGGER_NOT_REACHED")
            if sign * (entry - limit) > 0:
                blockers.append("GAP_BEYOND_ENTRY_LIMIT")
            if sign * (target - entry) <= 0 or reward <= 0:
                blockers.append("TARGET_DOES_NOT_COVER_STRESSED_COSTS")
            if stop <= 0:
                blockers.append("NONPOSITIVE_STRUCTURE_STOP")
            if not 0 < loss <= cap:
                blockers.append("STRUCTURAL_STOP_EXCEEDS_RISK_CAP")
            item.update(
                status="TRIGGERED" if not blockers else "NO_CANDIDATE",
                trigger=str(trigger),
                entry_lower=str(min(trigger, limit)),
                entry_upper=str(max(trigger, limit)),
                continuation_allowance_ticks=1,
                maximum_spread_ticks=2,
                stop=str(stop),
                target=str(target),
                quantity="1",
                exit_deadline=min(cutoff + timedelta(seconds=600), _dt(snapshot["phase_end"])).isoformat(),
                expires_at=expiry.isoformat(),
                estimated_stressed_stop_loss_cny=str(loss),
                estimated_stressed_target_net_cny=str(reward),
                rule_sha256=binding["rule_sha256"],
                last_bar=dict(one[-1]),
            )
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        if isinstance(error, KeyError):
            result["missing_field"] = str(error.args[0])
        if assessment.get("gaps"):
            result["data_gaps"] = list(assessment["gaps"])
        result["input_failure"] = str(error) if isinstance(error, ValueError) else "MISSING_OR_INVALID_RULE_INPUT"
        for item in result["evaluations"]:
            item.update(status="BLOCKED", blockers=[result["input_failure"]])
    triggered = [item for item in result["evaluations"] if item["status"] == "TRIGGERED"]
    result["candidate"] = triggered[0] if len(triggered) == 1 else None
    return result


_REASON_ZH = {
    "TRIGGER_NOT_REACHED": "尚未到触发位",
    "GAP_BEYOND_ENTRY_LIMIT": "已越过允许入场区间",
    "TARGET_DOES_NOT_COVER_STRESSED_COSTS": "目标空间不足以覆盖压力成本",
    "STRUCTURAL_STOP_EXCEEDS_RISK_CAP": "结构止损压力损失不在当前风险额度内",
    "NONPOSITIVE_STRUCTURE_STOP": "结构止损价无效",
    "DETERMINISTIC_ENTRY_SCOPE_MISMATCH": "不在本规则品种和模拟范围内",
    "DETERMINISTIC_BINDING_MISMATCH": "规则版本或策略绑定不匹配",
    "STRATEGY_DATA_REQUIREMENTS_UNSATISFIED": "现有策略资料门槛未满足",
    "MISSING_COMPLETED_1M_OR_FIVE_5M_BARS": "缺少已完成的一分钟K线或至少五根连续五分钟K线",
    "STALE_COMPLETED_BAR": "已完成K线超过规则允许时效",
    "NO_GOVERNED_COST": "当前受治理成本估算不可用",
    "QUOTE_RULE_BINDING_MISMATCH": "盘口与成本规则引用不匹配",
    "STALE_OR_FUTURE_QUOTE": "盘口过期或其时点晚于本轮快照",
    "INVALID_QUOTE_OR_RULE": "盘口价格、挂量或合约参数无效",
    "NON_TICK_PRICE": "价格不符合最小变动单位",
    "SPREAD_EXCEEDS_TWO_TICKS": "买卖价差超过两跳上限",
    "NO_ONE_LOT_CAPACITY": "当前额度不足一手",
    "PHASE_ENDED": "本交易时段已结束",
    "BAR_SOURCE_SCOPE_MISMATCH": "K线品种、周期或许可用途不匹配",
    "BAR_SOURCE_OR_DURATION_INVALID": "K线来源引用或实际周期无效",
    "BAR_DUPLICATE_OR_OVERLAP": "近期K线存在重复或重叠",
    "NAIVE_SOURCE_TIME": "来源时间缺少时区",
    "NONFINITE_SOURCE_NUMBER": "来源数值无效",
    "UNSUPPORTED_FEE_BASIS": "费用计价方式不受支持",
    "NEGATIVE_FEE": "费用参数为负数",
    "MISSING_OR_INVALID_RULE_INPUT": "规则输入缺失或格式无效",
}
_FIELD_ZH = {
    "research_bar_series": "一分钟和五分钟K线序列",
    "60": "一分钟K线序列",
    "300": "五分钟K线序列",
    "research_bar_coverage": "K线范围与周期说明",
    "research_bar_source_refs": "K线来源引用",
    "research_bar_permitted_uses": "K线许可用途",
    "proposal_reference_inputs": "计划参考资料",
    "governed_simulation": "受治理模拟成本",
    "quote_records": "当前盘口记录",
    "rule_binding": "合约成本规则绑定",
    "risk_facts": "当前风险事实",
    "available_risk": "可用风险额度",
    "single_request_cap": "单次风险上限",
    "max_quantity": "数量上限",
}


def chinese_summary(
    snapshot: Mapping[str, Any], evaluation: Mapping[str, Any], outcome: Mapping[str, Any] | None = None
) -> str:
    """Project only observed rule inputs and review outcomes into the brief."""
    records = snapshot.get("quote_records")
    quote = records[0] if isinstance(records, list) and records and isinstance(records[0], dict) else {}
    parts = ["生猪盘口买一" + str(quote.get("bid_price", "缺失")) + "／卖一" + str(quote.get("ask_price", "缺失"))]
    for item in evaluation["evaluations"]:
        side = "做多" if item["direction"] == "LONG" else "做空"
        reasons = [_REASON_ZH.get(reason, "原始阻断：" + reason) for reason in item["blockers"]]
        detail = "已触发" if item["status"] == "TRIGGERED" else "、".join(reasons) or "未形成候选"
        parts.append(side + "触发位" + str(item.get("trigger", "无法计算")) + "：" + detail)
    if evaluation.get("missing_field"):
        field = str(evaluation["missing_field"])
        parts.append("实际缺失字段：" + _FIELD_ZH.get(field, field))
    if evaluation.get("data_gaps"):
        parts.append("资料检查记录：" + "、".join(str(gap) for gap in evaluation["data_gaps"]))
    if evaluation.get("candidate"):
        if outcome is None:
            parts.append("候选直接送模型初步评审")
        elif outcome.get("candidate_ready") is True:
            parts.append("模型初步评审通过，待完整计划评审及确定性执行校验")
        elif outcome.get("failure_code"):
            parts.append("初步评审流程失败（" + str(outcome["failure_code"]) + "）")
        else:
            roles = {
                "pre_trade_critic": "交易前质疑",
                "portfolio": "组合评审",
                "risk_analyst": "风险评审",
                "main_synthesize": "Main汇总",
            }
            blocked = []
            for role, label in roles.items():
                trace = outcome.get("traces", {}).get(role, {})
                output = trace.get("output") or {}
                if trace and trace.get("status") != "COMPLETED":
                    blocked.append(label + "未完成")
                elif output and (
                    output.get("decision") != "CANDIDATE"
                    or output.get("severity") == "HIGH"
                    or role == "pre_trade_critic"
                    and output.get("critic_verdict") != "PASS"
                ):
                    blocked.append(label + "未通过")
            parts.append("初步送审后暂缓：" + "、".join(blocked or ["未形成可推进候选"]))
    return "；".join(parts) + "。"
