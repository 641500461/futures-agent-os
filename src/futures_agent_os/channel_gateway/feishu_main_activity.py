"""Deterministic activity digests from committed, scoped Main workflows.

Only the private transport database is written. A source read, model output or
notification never invokes a model or acquires trading authority.
"""

from __future__ import annotations

import json
import hashlib
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, text

from futures_agent_os.learning_review.arch_learning import normalized

from .contracts import OutboundNotification
from .durable import PostgresGatewayStore
from .feishu_main_push import binding_key
from .lh_i_operator_overview import validate_config
from .grok_pull import digest

_BAR_RULE = "arch008-multiframe-bars/1"
_ENTRY_RULES = frozenset({"lh-structural-range-reversal/1", _BAR_RULE})


def _bar_gate(result: dict[str, Any]) -> str | None:
    """Describe a recorded rule gate without implying a model or market verdict."""
    if result.get("rule_version") != _BAR_RULE:
        return None
    reason = result.get("rule_input_failure")
    if reason in {"HISTORICAL_SCREEN_NOT_PASSED", "INDEPENDENT_REVIEW_REQUIRED", "HISTORICAL_COST_MISMATCH"}:
        return "held"
    if reason in {"OFF_SCREENED_MINUTE", "OUTSIDE_SCREENED_PHASE", "INSUFFICIENT_PHASE_TIME", "BEFORE_SCREENED_CUTOFF"}:
        return "closed"
    if reason == "ENTRY_SPREAD_OUT_OF_RANGE":
        return "no_trade"
    if reason in {
        "STRATEGY_DATA_REQUIREMENTS_UNSATISFIED",
        "CURRENT_MINUTE_NOT_OBSERVED",
        "LATEST_QUOTE_MISMATCH",
        "STALE_OR_FUTURE_QUOTE",
        "NO_GOVERNED_COST",
        "INVALID_OR_MISSING_LEVEL_ONE_BOOK",
        "INVALID_QUOTE_SOURCE_OR_CLOCK",
        "UNQUALIFIED_MINUTE_SUFFIX",
        "FINAL_MINUTE_BARS_REQUIRED",
        "PRIOR_DAILY_BARS_REQUIRED",
        "INCOMPLETE_PRIOR_TRADING_DAYS",
        "BAR_SOURCE_SCOPE_MISMATCH",
        "INVALID_MINUTE_BARS",
        "FINAL_BAR_GAP",
        "UNALIGNED_FINAL_MINUTES",
        "UNBOUND_MINUTE_BARS",
        "BAR_NOT_VISIBLE_OR_UNBOUND",
        "INVALID_DAILY_SEQUENCE",
        "INVALID_DAILY_CANDLE",
        "NO_TRADED_VOLUME",
        "NO_HIGHER_TIMEFRAME_VOLUME",
        "MISSING_COMPLETED_WEEK",
        "INCOMPLETE_WEEK",
        "QUOTE_RULE_BINDING_MISMATCH",
    }:
        return "data"
    return None


def activity_sources(
    engine: Engine,
    config: dict[str, Any],
    *,
    seen_run_ids: tuple[str, ...] = (),
    details_since: datetime | None = None,
    include_details: bool = True,
) -> list[dict[str, Any]]:
    """Return unseen terminal run identities; decode details only when requested.

    details_since is used only for explicit first-install catch-up selection.
    With no details_since all unseen runs are detailed, including late commits
    with old timestamps. Returned metadata also includes older bootstrap runs so
    that the durable baseline can suppress their historical replay.
    """
    instruments = validate_config(config)
    p: dict[str, Any] = dict(
        account=config["account_id"].removeprefix("simulation_account_"),
        typed=config["account_id"],
        scope=config["decision_scope"],
        strategy=config["strategy_ref"],
        config=config["config_version"],
        instruments=list(instruments),
        seen=list(seen_run_ids),
    )
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
        with c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            c.execute(text("SET LOCAL statement_timeout = '10s'"))

            def rows(sql: str) -> list[dict[str, Any]]:
                return [dict(row) for row in c.execute(text(sql), p).mappings()]

            installed = rows("""SELECT /* activity:binding */ producer_id,config_version FROM fao.arch_producer_binding
                WHERE account_id::text=:account AND decision_scope=:scope""")
            if len(installed) != 1 or installed[0] != dict(producer_id="internal-main", config_version=p["config"]):
                raise ValueError("EXACT_INSTALLED_INTERNAL_CONFIG_REQUIRED")
            if not rows("""SELECT /* activity:strategy */ 1 AS present FROM fao.arch_producer_strategy
                WHERE account_id::text=:account AND decision_scope=:scope AND strategy_ref=:strategy"""):
                raise ValueError("EXACT_INSTALLED_STRATEGY_REQUIRED")
            if not rows(
                """SELECT /* activity:account */ 1 AS present FROM fao.grok_simulation_account WHERE account_id::text=:account"""
            ):
                raise ValueError("EXACT_CANONICAL_ACCOUNT_REQUIRED")
            # Current installation is validated above; historical ownership is
            # stable across config/generation changes, including late terminals.
            runs = rows("""SELECT /* activity:runs */ r.run_id,r.run_status,r.created_at,r.updated_at,
                upper(r.trigger_payload->>'instrument') AS instrument
                FROM agent_checkpoint.v3_autonomy_workflow_run r
                WHERE r.run_status IN ('COMPLETED','DEFERRED','FAILED')
                AND NOT (r.run_id::text=ANY(CAST(:seen AS text[])))
                AND r.trigger_payload->>'account_id' IN (:account,:typed)
                AND r.trigger_payload->>'decision_scope'=:scope
                AND upper(r.trigger_payload->>'instrument')=ANY(CAST(:instruments AS text[]))
                AND (EXISTS (SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id
                    AND pc.task_key='arch007:producer-claim'
                    AND pc.content->'producer_claim'->>'producer_id'='internal-main'
                    AND pc.content->'producer_claim'->>'account_id'=:account
                    AND pc.content->'producer_claim'->>'decision_scope'=:scope)
                OR (r.trigger_idempotency_key LIKE 'arch002:%'
                    AND r.trigger_origin IN ('SCHEDULE','MARKET','ACCOUNT','SYSTEM')
                    AND NOT EXISTS (SELECT 1 FROM agent_shadow.expert_trace pc
                        WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim')))
                ORDER BY r.updated_at,r.run_id""")
            detailed = [
                r for r in runs if include_details and (details_since is None or r["updated_at"] >= details_since)
            ]
            p["runs"] = [str(r["run_id"]) for r in detailed]
            by_run = {str(r["run_id"]): r for r in runs}
            for r in detailed:
                r.update(calls=[], results=[], orders=[], fills=[], snapshot=None)
            if detailed:
                # Restrict identities before extracting large trace JSONB.
                calls = rows("""WITH selected AS MATERIALIZED (
                    SELECT run_id,task_key,
                    CASE WHEN jsonb_typeof(content)='object' THEN content-'input' ELSE '{}'::jsonb END AS content
                    FROM agent_shadow.expert_trace
                    WHERE run_id=ANY(CAST(:runs AS uuid[])) AND task_key<>'arch007:producer-claim')
                    SELECT /* activity:calls */ run_id,task_key,content->>'status' AS status,
                    content->>'failure_code' AS failure_code,content->'budget'->'tokens' AS token_cap,
                    content->>'implementation_kind' AS implementation_kind,
                    content->>'availability_issue' AS availability_issue,
                    CASE WHEN jsonb_typeof(content#>'{output,roles}')='array'
                        THEN (content#>'{output,roles}') ? 'strategy' END AS strategy_requested,
                    CASE WHEN jsonb_typeof(content#>'{output,roles}')='array'
                        THEN jsonb_array_length(content#>'{output,roles}')=0 END AS roles_empty,
                    content#>>'{output,decision}' AS decision,
                    content#>>'{output,critic_verdict}' AS critic_verdict,
                    content#>>'{validation_failure,code}' AS validation_code,
                    content->>'timeout_classification' AS timeout_classification,
                    content#>>'{provider_receipt,status}' AS provider_status,
                    content#>>'{provider_receipt,provider_failure,code}' AS provider_failure_code,
                    content#>'{provider_receipt,timed_out}' AS provider_timed_out,
                    content->'deadline_exceeded' AS deadline_exceeded,
                    content->'provider_receipt'->'usage'->'totalTokens' AS total_tokens
                    FROM selected WHERE content->>'implementation_kind'='LLM_PROVIDER'""")
                for call in calls:
                    by_run[str(call["run_id"])]["calls"].append(call)
                for result in rows("""WITH selected AS MATERIALIZED (
                    SELECT run_id,
                    CASE WHEN jsonb_typeof(content)='object' THEN content-'traces' ELSE '{}'::jsonb END AS content
                    FROM agent_shadow.artifact WHERE run_id=ANY(CAST(:runs AS uuid[])) AND kind='OPPORTUNITY_SCAN')
                    SELECT /* activity:results */ run_id,content->>'decision' AS decision,
                    content->>'failure_code' AS failure_code,content->>'summary' AS summary,
                    content->'research_result'->>'summary' AS research_summary,
                    content->'internal_runtime'->>'reason' AS owner_reason,
                    content->'internal_runtime'->>'outcome' AS owner_outcome,
                    content->'candidate_ready' AS candidate_ready,
                    content->>'evaluation_status' AS evaluation_status,
                    content->'deterministic_entry'->'candidate' AS rule_candidate,
                    content->'deterministic_entry'->>'version' AS rule_version,
                    content->'deterministic_entry'->>'input_failure' AS rule_input_failure,
                    content#>>'{deterministic_entry,evaluations,0,status}' AS long_check,
                    content#>>'{deterministic_entry,evaluations,1,status}' AS short_check,
                    content->'research_proposal_gaps' AS proposal_gaps,
                    content->'strategy_data_assessment'->'gaps' AS data_gaps
                    FROM selected"""):
                    by_run[str(result["run_id"])]["results"].append(result)
                for snapshot in rows("""SELECT /* activity:snapshots */ run_id,
                    CASE WHEN jsonb_typeof(content->'research_quote_window'->'records')='array'
                        THEN jsonb_array_length(content->'research_quote_window'->'records') END AS quote_samples,
                    jsonb_build_object(
                        'bid_price',content->'quote_records'->0->'bid_price',
                        'ask_price',content->'quote_records'->0->'ask_price',
                        'bid_size',content->'quote_records'->0->'bid_size',
                        'ask_size',content->'quote_records'->0->'ask_size') AS quote,
                    jsonb_build_object(
                        'first_bid',content#>'{research_quote_window,records,0,bid_price}',
                        'last_bid',content#>'{research_quote_window,records,-1,bid_price}',
                        'first_ask',content#>'{research_quote_window,records,0,ask_price}',
                        'last_ask',content#>'{research_quote_window,records,-1,ask_price}') AS quote_path,
                    jsonb_build_object(
                        'open',content#>'{research_bar_series,60,research_bars,0,open}',
                        'close',content#>'{research_bar_series,60,research_bars,-1,close}') AS minute_path,
                    jsonb_build_object(
                        'open',content#>'{research_bar_series,300,research_bars,0,open}',
                        'close',content#>'{research_bar_series,300,research_bars,-1,close}') AS five_minute_path,
                    CASE WHEN jsonb_typeof(content->'research_bar_series'->'60'->'research_bars')='array'
                        THEN jsonb_array_length(content->'research_bar_series'->'60'->'research_bars') END AS minute_bars,
                    CASE WHEN jsonb_typeof(content->'research_bar_series'->'300'->'research_bars')='array'
                        THEN jsonb_array_length(content->'research_bar_series'->'300'->'research_bars') END AS five_minute_bars
                    FROM agent_shadow.artifact WHERE run_id=ANY(CAST(:runs AS uuid[])) AND kind='SNAPSHOT'"""):
                    by_run[str(snapshot["run_id"])]["snapshot"] = snapshot
                # Economic counts are explicitly linked to these canonical Main
                # intent/run identities, never attributed from account history.
                for order in rows("""SELECT DISTINCT /* activity:orders */ r.run_id,x.order_id
                    FROM fao.arch_trade_intent i JOIN agent_checkpoint.v3_autonomy_workflow_run r
                    ON i.request_key='arch007:'||r.run_id::text
                    JOIN fao.grok_simulation_order entry ON entry.order_id=i.order_id
                    JOIN fao.grok_simulation_order x ON x.plan_id=entry.plan_id
                    WHERE r.run_id=ANY(CAST(:runs AS uuid[]))
                    AND entry.account_id::text=:account AND x.account_id::text=:account
                    AND upper(x.instrument)=upper(r.trigger_payload->>'instrument')
                    AND entry.producer_claim->>'producer_id'='internal-main'
                    AND entry.producer_claim->>'account_id'=:account
                    AND entry.producer_claim->>'decision_scope'=:scope"""):
                    by_run[str(order["run_id"])]["orders"].append(str(order["order_id"]))
                p["orders"] = list({oid for r in detailed for oid in r["orders"]})
                for fill in rows("""SELECT /* activity:fills */ fill_id,order_id FROM fao.grok_simulation_fill
                    WHERE order_id=ANY(CAST(:orders AS uuid[]))"""):
                    for r in detailed:
                        if str(fill["order_id"]) in r["orders"]:
                            r["fills"].append(str(fill["fill_id"]))
            return normalized(runs)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("AWARE_ACTIVITY_TIME_REQUIRED")
    return value.astimezone(UTC)


def _activity_time(run: dict[str, Any]) -> datetime:
    value = run["updated_at"]
    return _aware(datetime.fromisoformat(value) if isinstance(value, str) else value)


def _model_failures(run: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in run["calls"] if c.get("failure_code") or c.get("status") in {"FAILED", "DEFERRED"}]


def _activity_kind(run: dict[str, Any]) -> str:
    """Faults take precedence over proposals; completion alone is no decision."""
    results = run["results"]
    if _model_failures(run):
        return "model"
    if any(a.get("failure_code") in {"EXPIRED_OR_NO_SOURCE", "RECOVERY_STRATEGY_DATA_BLOCKED"} for a in results):
        return "data"
    if run["run_status"] == "FAILED" or any(a.get("failure_code") for a in results):
        return "incomplete"
    if not run["calls"] and len(results) == 1 and results[0].get("rule_version") in _ENTRY_RULES:
        entry = results[0]
        if gate := _bar_gate(entry):
            return gate
        if entry.get("rule_input_failure") in {
            "STRATEGY_DATA_REQUIREMENTS_UNSATISFIED",
            "MISSING_COMPLETED_1M_OR_FIVE_5M_BARS",
            "STALE_COMPLETED_BAR",
            "STALE_OR_FUTURE_QUOTE",
            "NO_GOVERNED_COST",
        }:
            return "data"
        if (
            entry.get("decision") == "NO_TRADE"
            and entry.get("candidate_ready") is False
            and {entry.get("long_check"), entry.get("short_check")} == {"NO_CANDIDATE"}
        ):
            return "no_trade"
    if not run["calls"] or any(c.get("status") != "COMPLETED" for c in run["calls"]):
        return "incomplete"
    if run["orders"] or run["fills"]:
        return "execution"
    decisions = {a.get("decision") for a in results}
    if decisions == {"NO_TRADE"}:
        return "no_trade"
    if decisions in ({"DEFER"}, {"CANDIDATE"}):
        return "defer"
    return "incomplete"


def _number(value: Any) -> str | None:
    # Frozen numeric fields are data, never text copied into the brief.
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0 or number > Decimal("1e12"):
            return None
        return format(number.normalize(), "f")
    except InvalidOperation:
        return None


def _recorded_material(run: dict[str, Any], kind: str) -> str:
    snapshot = run.get("snapshot") or {}
    parts = []
    samples = snapshot.get("quote_samples")
    if type(samples) is int and samples >= 0:
        parts.append(f"盘口采样{samples}次")
    quote = snapshot.get("quote") or {}
    bid, ask, bid_size, ask_size = (
        _number(quote.get(key)) for key in ("bid_price", "ask_price", "bid_size", "ask_size")
    )
    if bid is not None and ask is not None:
        sizes = f"（{bid_size}手）" if bid_size is not None else ""
        ask_sizes = f"（{ask_size}手）" if ask_size is not None else ""
        parts.append(f"买一{bid}{sizes}／卖一{ask}{ask_sizes}")
    for key, label in (("minute_bars", "1分钟K线"), ("five_minute_bars", "5分钟K线")):
        count = snapshot.get(key)
        if type(count) is int and count >= 0:
            parts.append(f"{label}{count}根")
    path = snapshot.get("quote_path") or {}
    if type(samples) is int and samples >= 2:
        prices = [_number(path.get(key)) for key in ("first_bid", "last_bid", "first_ask", "last_ask")]
        if all(price is not None for price in prices):
            parts.append(f"采样买一/卖一首→末：{prices[0]}/{prices[2]}→{prices[1]}/{prices[3]}（报价，非成交）")
    for key, count_key, label in (
        ("minute_path", "minute_bars", "1分钟"),
        ("five_minute_path", "five_minute_bars", "5分钟"),
    ):
        path = snapshot.get(key) or {}
        opening, closing = _number(path.get("open")), _number(path.get("close"))
        count = snapshot.get(count_key)
        if type(count) is int and count > 0 and opening is not None and closing is not None:
            parts.append(f"{label}K线窗口首根开盘{opening}→末根收盘{closing}")
            break
    if not parts:
        return "本轮未记录可展示的具体分析输入"
    prefix = "当时冻结资料：" if kind in {"model", "data", "incomplete"} else ""
    return prefix + "；".join(parts)


def _current_analysis(summary: str) -> str:
    # Historical sections are context, never the present run's rationale.
    return re.split(
        r"\b(?:historical context|prior research|previous research|background research|learning context|"
        r"historical pilot|prior pilot|previous pilot|pilot history)\b|历史(?:背景|研究|试点|上下文)",
        summary,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()


def _analysis_excerpt(summary: str) -> str | None:
    current = re.sub(r"^NO_ELIGIBLE_CANDIDATE\s+at\b.*?[.:]\s+|^[A-Z_]+[.:]\s*", "", _current_analysis(summary))

    def safe_excerpt_text(value: str) -> str:
        value = re.sub(
            r"https?://\S+|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|"
            r"\b[0-9a-fA-F]{16,}\b|\b[\w.-]+:[\w:./-]+",
            "[引用省略]",
            value,
        )
        return " ".join(value.split()).strip(" :;，。")

    # Skip only the observed empty intro, and only when a single concrete
    # current sentence follows. Multiple/later/resolved clauses keep the old path.
    boilerplate = (
        "The exact DCE.I2701 current-quote contract has sufficient data for analysis, "
        "but Strategy deferred without a candidate artifact."
    )
    compact = " ".join(current.split())
    if summary.startswith("NO_ELIGIBLE_CANDIDATE.") and compact.startswith(boilerplate + " "):
        remainder = compact[len(boilerplate) :].strip()
        sentences = re.split(r"(?<=[.!?。！？])\s+", remainder)
        safe_detail = safe_excerpt_text(remainder)
        if (
            len(sentences) == 1
            and len(safe_detail) <= 240
            and safe_detail.endswith((".", "!", "?", "。", "！", "？"))
            and remainder.endswith((".", "!", "?", "。", "！", "？"))
            and not re.search(
                r"\b(?:historical|prior|previous|previously|yesterday|tomorrow|earlier|later|resolved|superseded)\b",
                remainder,
                re.IGNORECASE,
            )
        ):
            current = remainder
    current = safe_excerpt_text(current)
    if not current or current == "[引用省略]":
        return None
    if len(current) <= 240:
        return current
    # Prefer a complete leading sentence. An unfamiliar judgment is quoted,
    # never paraphrased into a stronger conclusion.
    sentences = re.split(r"(?<=[.!?。！？])\s+", current)
    complete = ""
    for sentence in sentences:
        if len(complete) + len(sentence) + 1 > 240:
            break
        complete = (complete + " " + sentence).strip()
    return complete or current[:240] + "…"


def _recorded_stage(run: dict[str, Any], kind: str) -> str:
    if run["orders"] or run["fills"]:
        return "已记录关联模拟订单或成交"
    if kind in {"model", "data", "incomplete"}:
        return "分析未完成，未记录关联模拟订单"
    results = run["results"]
    if any(a.get("candidate_ready") is True for a in results):
        if any(a.get("owner_outcome") in {"REJECTED", "REJECT"} for a in results):
            return "候选已形成，确定性交易所有者拒绝，未下单"
        full_calls = [c for c in run["calls"] if str(c.get("task_key", "")).startswith("arch007:")]
        if full_calls:
            return f"候选已形成，完整计划阶段记录{len(full_calls)}次模型调用，未记录关联模拟订单"
        return "候选已形成，尚未记录完整计划阶段模型调用或关联模拟订单"
    if any(a.get("candidate_ready") is False for a in results):
        return "研究尚未形成可推进的交易候选，未进入完整交易计划阶段"
    return "未记录关联模拟订单；候选推进状态未记录"


def _localized_research_reason(summary: str, result: dict[str, Any], snapshot: dict[str, Any]) -> str | None:
    """Translate recognized negative findings; never infer a thesis from quotes."""
    current = _current_analysis(summary)
    lower = re.sub(r"^[A-Z_]+:\s*", "", current).lower()
    prefix = "未找到符合条件的交易机会；" if summary.startswith("NO_ELIGIBLE_CANDIDATE") else ""
    reasons = []
    gaps = result.get("data_gaps") or []
    quote_gap = "NEED_MORE_DATA:quotes" in gaps or "need_more_data:quotes" in lower
    if quote_gap:
        if snapshot.get("quote_samples") == 1:
            reason = "只有1次盘口快照，样本不足"
            if "not persistence" in lower or "not sustained" in lower:
                reason += "，无法判断挂单差异能否持续"
                if "directional edge after costs" in lower:
                    reason += "或在扣除成本后形成交易机会"
            reasons.append(reason)
        else:
            reasons.append("报价窗口未达到本轮策略所需的数据条件")
        return prefix + "；".join(reasons)
    recorded_findings = (
        (
            "neither direction has a defensible net-of-cost exit",
            "多空两边都缺少扣除成本后仍合理的退出位置",
        ),
        (
            "neither direction supports an entry band, a structural stop, and a plausible exit that clears governed costs",
            "多空两边都缺少明确入场区间、有依据的止损和能覆盖交易成本的退出位置",
        ),
        (
            "unchanged quote prices and reversing displayed size do not support a cost-clearing exit and defensible stop in either direction",
            "报价没有变，挂单量的偏向在反转，未找到能覆盖成本的退出位置和有依据的止损",
        ),
    )
    compact = " ".join(lower.split())
    # This complete recorded judgment is translated only as a model finding;
    # surrounding unfamiliar/resolved prose must keep its existing excerpt path.
    exact_registered_finding = (
        "no_eligible_candidate. the exact registered dce.i2701 quote contract is data-sufficient, "
        "but unchanged bid/ask prices and a narrowing displayed bid advantage do not establish "
        "a cost-clearing move in either direction."
    )
    # Complete observed current-content fingerprints avoid embedding private
    # references/transcripts and reject every unknown extra statement.
    current_sha256 = hashlib.sha256(compact.encode("utf-8")).hexdigest()
    first_observed = (
        result.get("candidate_ready") is False
        and current_sha256 == "4b1b1614d3a2b6d37f7f331bdeba54bb177a4ce9ee467bd68af7b5a94de5189e"
    )
    if compact == exact_registered_finding or first_observed:
        return prefix + "原判断认为：报价未变、买方挂单优势减弱，尚看不到多空任一方向覆盖成本的空间"
    exact_stalled_retracement = (
        "no_eligible_candidate. the exact dce.i2701 current-quote contract has sufficient data for analysis, "
        "but strategy deferred without a candidate artifact. "
        "the retracement has stalled in the sampled quotes, and neither a continuation short nor a rebound long "
        "has a defensible entry band, post-cost exit, or structural stop."
    )
    second_observed = (
        result.get("candidate_ready") is False
        and current_sha256 == "92f4050b3db75823b5f06b1cef7b7dd57bb7cfe60118186ff47efca403377bf1"
    )
    if compact == exact_stalled_retracement or second_observed:
        return prefix + "原判断认为：报价回落后停住，多空均缺少有依据的入场区间、扣除成本后的退出位置和结构止损"
    for finding, translated in recorded_findings:
        if re.search(r"\b" + re.escape(finding) + r"\b", compact):
            return prefix + translated
    if re.search(r"(?:only one|single).{0,35}(?:sample|quote)|(?:sparse|insufficient).{0,20}(?:quote|sample)", lower):
        reasons.append("研究记录指出报价样本不足，无法确认持续性")
    if re.search(
        r"\b(?:directional signals|signals|directional evidence) (?:remain|are|is) (?:mixed|conflicting|inconsistent)\b"
        r"|\b(?:directional signals|signals) conflict\b",
        lower,
    ):
        reasons.append("研究记录中的方向信号不一致")
    if not quote_gap and re.search(
        r"(?:insufficient|no|not|lack|weak|unclear|unproven).{0,45}(?:after.cost edge|net edge|edge after costs)"
        r"|(?:cost|fees|slippage).{0,25}(?:exceed|outweigh|erode)",
        lower,
    ):
        reasons.append("尚未证明扣除手续费和滑点后仍有足够优势")
    if re.search(
        r"\b(?:no|without|lacks?|missing) (?:a |an )?(?:defensible|structural|credible|valid|evidence.based) stop\b"
        r"|\b(?:stop|invalidation) (?:is |remains )?(?:unclear|undefined|unsupported|not defensible)\b",
        lower,
    ):
        reasons.append("尚缺有依据的止损或失效位置")
    if re.search(
        r"(?:does not establish|neither).{0,220}(?:directional thesis|supported target).{0,180}(?:stop|invalidation)",
        lower,
    ):
        return prefix + "现有研究尚未支持有目标、退出和止损依据且可覆盖成本的方向判断"
    # Preserve explicit propositions, including unfamiliar surrounding prose;
    # quotes alone never create these economic judgments.
    if re.search(
        r"\b(?:do not|does not|cannot|can't) establish\b[^.!?]{0,100}\b(?:continuation|reversal)\b[^.!?]{0,100}\bafter costs\b",
        compact,
    ):
        reasons.append("原判断未确认扣除成本后仍有空间的延续或反转机会")
    if re.search(r"\bdoes not establish\b.{0,60}\bdurable short signal\b", compact):
        reasons.append("盘口差异未能确认持续做空信号")
    if re.search(r"\bhistorical bid is not a validated exit\b", compact):
        reasons.append("历史买价不能作为已验证的退出位置")
    hypothetical = re.search(
        r"hypothetical long from the ([0-9.]+) ask to the prior ([0-9.]+) bid "
        r"nets about cny ([0-9.]+) per lot after governed fees and before slippage",
        compact,
    )
    if hypothetical:
        entry, exit_price, net = (_number(v) for v in hypothetical.groups())
        if all(v is not None for v in (entry, exit_price, net)):
            reasons.append(
                f"原判断假设从卖一{entry}做多、按历史买一{exit_price}退出，扣手续费后约{net}元/手，尚未计滑点"
            )
    if re.search(r"\bturns negative with one additional adverse tick per leg\b", compact):
        reasons.append("原判断指出入场和退出各多承受1跳不利滑点即转为负值")
    if re.search(r"\bshort no gross gain\b", compact) and re.search(r"\blong no gross gain\b", compact):
        reasons.append("原判断对照观察过的价位，假设多空退出在扣费前均无价差收益")
    if not reasons:
        return None
    return prefix + "；".join(reasons)


def _recorded_reason(run: dict[str, Any], kind: str) -> str:
    if kind == "held":
        return {
            "HISTORICAL_SCREEN_NOT_PASSED": "该合约未通过历史验证，未发起模型评审",
            "INDEPENDENT_REVIEW_REQUIRED": "策略仍待独立复核，未发起模型评审",
            "HISTORICAL_COST_MISMATCH": "当前经济参数与历史验证不一致，未发起模型评审",
        }[run["results"][0]["rule_input_failure"]]
    if kind == "closed":
        return "本轮不在已验证时段或剩余时间不足"
    if kind == "execution":
        return "已有模拟订单或成交记录"
    if kind == "model":
        over_cap = any(
            type(c.get("total_tokens")) is int
            and type(c.get("token_cap")) is int
            and c["total_tokens"] > c["token_cap"]
            for c in _model_failures(run)
        )
        return "模型用量超过本次调用上限，分析未完成" if over_cap else "模型调用或结果校验未通过，分析未完成"
    if kind == "data":
        for result in run["results"]:
            gaps = result.get("data_gaps")
            if (
                result.get("failure_code") == "RECOVERY_STRATEGY_DATA_BLOCKED"
                and isinstance(gaps, list)
                and "NEED_MORE_DATA:quotes" in gaps
                and not run["calls"]
            ):
                snapshot = dict(run.get("snapshot") or {})
                if type(snapshot.get("quote_samples")) is not int:
                    snapshot.pop("quote_samples", None)
                reason = _localized_research_reason("", result, snapshot)
                if reason:
                    return reason + "；本轮资料条件未满足，未调用策略专家"
        return "当时缺少可用行情或资料，未作判断"
    if kind == "incomplete":
        return "本轮未形成可确认的分析结论，具体原因需查看运行记录"
    for result in run["results"]:
        summary = result.get("research_summary") or result.get("summary")
        if not isinstance(summary, str):
            continue
        localized = _localized_research_reason(summary, result, run.get("snapshot") or {})
        if localized:
            return localized
        if summary.startswith("NO_ELIGIBLE_CANDIDATE") or result.get("research_summary"):
            excerpt = _analysis_excerpt(summary)
            stop = "本轮选择不交易" if kind == "no_trade" else "本轮暂缓"
            if summary.startswith("NO_ELIGIBLE_CANDIDATE"):
                stop = "未找到符合条件的交易机会"
            gaps = (result.get("data_gaps") or []) + (result.get("proposal_gaps") or [])
            if gaps:
                stop += f"；本轮记录{len(gaps)}项资料或研究条件缺口"
            return stop + (f"；原判断摘录（未自动翻译）：“{excerpt}”" if excerpt else "")
        # Technical owner strings and references remain in the durable record.
        if re.search(r"[\u4e00-\u9fff]", summary) and not re.search(
            r"[A-Za-z_]{3,}|[0-9a-fA-F]{16,}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|https?://", summary
        ):
            return " ".join(summary.split())[:180]
    if kind == "no_trade":
        return "本轮分析选择不交易"
    if any(a.get("owner_reason") == "FULL_PLAN_PHASE_REQUIRED" for a in run["results"]):
        return "已有初步判断，完整模拟交易方案尚未形成"
    return "本轮暂缓，尚不具备推进模拟交易的条件"


def activity_text(runs: list[dict[str, Any]], instruments: tuple[str, ...], source_ref: str) -> str:
    if not runs:
        raise ValueError("ACTUAL_TERMINAL_MAIN_ACTIVITY_REQUIRED")
    # Exact source/run identities remain in projector state without printing
    # machine references in the operator's brief.
    orders = {o for r in runs for o in r["orders"]}
    fills = {f for r in runs for f in r["fills"]}
    lines = ["Main 运行简报（仅研究与模拟）"]
    if fills:
        lines.append(f"本批分析关联模拟成交{len(fills)}笔、订单{len(orders)}笔。")
    elif orders:
        lines.append(f"本批分析关联模拟订单{len(orders)}笔，尚无关联成交。")
    else:
        lines.append("这批分析没有触发模拟下单或成交。")
    ready_count = sum(any(a.get("candidate_ready") is True for a in r["results"]) for r in runs)
    unknown_count = sum(not any(type(a.get("candidate_ready")) is bool for a in r["results"]) for r in runs)
    if unknown_count:
        lines.append(f"已记录可推进候选{ready_count}轮（另{unknown_count}轮未记录候选状态）。")
    else:
        lines.append(f"这批{len(runs)}轮中，{ready_count}轮形成可推进的候选。")
    shanghai = ZoneInfo("Asia/Shanghai")
    start = min(_activity_time(r) for r in runs).astimezone(shanghai)
    end = max(_activity_time(r) for r in runs).astimezone(shanghai)
    end_text = end.strftime("%H:%M") if start.date() == end.date() else end.strftime("%m月%d日 %H:%M")
    time_range = start.strftime("%m月%d日 %H:%M")
    if start.replace(second=0, microsecond=0) != end.replace(second=0, microsecond=0):
        time_range += "—" + end_text
    lines.append(f"分析结束时间：{time_range}（北京时间）")
    kinds = {
        "held": "策略未获准入",
        "closed": "非开仓时段",
        "execution": "已进入模拟执行",
        "no_trade": "主动不交易",
        "defer": "暂缓",
        "model": "模型异常",
        "data": "数据不足或过期",
        "incomplete": "分析未完成或结论待核实",
    }
    for instrument in instruments:
        scoped = [r for r in runs if r["instrument"] == instrument]
        if not scoped:
            continue
        product = re.sub(r"[0-9]+$", "", instrument.upper())
        name = {"DCE.LH": "生猪", "DCE.I": "铁矿石"}.get(product, instrument)
        scoped_orders = {o for r in scoped for o in r["orders"]}
        scoped_fills = {f for r in scoped for f in r["fills"]}
        detail = (
            f"，关联模拟订单{len(scoped_orders)}笔、成交{len(scoped_fills)}笔" if scoped_orders or scoped_fills else ""
        )
        lines.append(f"\n{name}：新增{len(scoped)}轮分析{detail}。")
        for kind, label in kinds.items():
            matching = [r for r in scoped if _activity_kind(r) == kind]
            if not matching:
                continue
            latest = max(matching, key=lambda r: (_activity_time(r), r["run_id"]))
            at = _activity_time(latest).astimezone(shanghai)
            at_text = at.strftime("%H:%M") if start.date() == end.date() else at.strftime("%m月%d日 %H:%M")
            lines.append(f"• {label}{len(matching)}轮；最近{at_text}。")
            lines.append(f"  看了什么：{_recorded_material(latest, kind)}。")
            lines.append(f"  停在哪：{_recorded_stage(latest, kind)}。")
            lines.append(f"  为什么：{_recorded_reason(latest, kind).rstrip('。')}。")
    return "\n".join(lines)


_NON_CONNECTION_PROVIDER_ERRORS = frozenset(
    {
        "badRequest",
        "unauthorized",
        "contextWindowExceeded",
        "sandboxError",
        "usageLimitExceeded",
        "sessionBudgetExceeded",
        "cyberPolicy",
        "threadRollbackFailed",
    }
)
_PROVIDER_VALIDATION_FAILURES = frozenset(
    {
        "PROVIDER_PROFILE_MISMATCH",
        "PROVIDER_POLICY_VIOLATION",
        "PROVIDER_RECEIPT_INVALID",
    }
)


def _nomination_summary(runs: list[dict[str, Any]]) -> str | None:
    """Count validated trace facts per run, without quoting model/provider prose.

    Existing cursors and legacy aggregate counts remain unchanged. Unknown old
    projections do not become zero nominations. Contradictory copies fail closed.
    """
    grouped: dict[tuple[str, str], set[tuple[str | bool | None, ...]]] = {}
    fields = (
        "status",
        "failure_code",
        "validation_code",
        "decision",
        "critic_verdict",
        "timeout_classification",
        "provider_status",
        "provider_timed_out",
        "deadline_exceeded",
        "availability_issue",
        "provider_failure_code",
    )
    for run in runs:
        for call in run.get("calls", []):
            role = call.get("task_key")
            if call.get("implementation_kind") != "LLM_PROVIDER" or role not in ("strategy", "pre_trade_critic"):
                continue
            group_key = (str(run["run_id"]), role)
            signature = tuple(
                value if isinstance(value, (str, bool)) or value is None else "INVALID_FIELD"
                for field in fields
                for value in (call.get(field),)
            )
            grouped.setdefault(group_key, set()).add(signature)
    if not grouped:
        return None
    counts = dict(
        candidate=0, known=0, invalid=0, local=0, provider=0, unknown=0, conflict=0, critic_unknown=0, critic_conflict=0
    )
    verdicts = dict(PASS=0, REVISE=0, REJECT=0, DEFER=0)
    for (_, role), signatures in grouped.items():
        if len(signatures) != 1:
            counts["conflict" if role == "strategy" else "critic_conflict"] += 1
            continue
        (
            status,
            failure,
            validation,
            decision,
            verdict,
            timeout,
            provider,
            timed_out,
            deadline,
            issue,
            provider_failure,
        ) = next(iter(signatures))
        success = (
            status == "COMPLETED"
            and failure in (None, "")
            and validation in (None, "")
            and provider == "completed"
            and timed_out is False
            and deadline in (None, False)
            and timeout is None
            and issue is None
            and provider_failure is None
            and decision in ("CANDIDATE", "NO_TRADE", "DEFER")
        )
        if role == "pre_trade_critic":
            if success and isinstance(verdict, str) and verdict in verdicts:
                verdicts[verdict] += 1
            else:
                counts["critic_unknown"] += 1
            continue
        if success and decision in ("CANDIDATE", "NO_TRADE", "DEFER"):
            counts["known"] += 1
            counts["candidate"] += decision == "CANDIDATE"
        elif status in ("DEFERRED", "FAILED") and failure:
            if validation == "STRATEGY_MAX_LOSS_INVALID":
                counts["invalid"] += 1
            elif (
                validation not in (None, "")
                or failure in _PROVIDER_VALIDATION_FAILURES
                or provider_failure in _NON_CONNECTION_PROVIDER_ERRORS
            ):
                counts["unknown"] += 1
            elif timeout == "LOCAL_TRANSPORT_TIMER":
                counts["local"] += 1
            elif provider in ("failed", "FAILED"):
                counts["provider"] += 1
            else:
                counts["unknown"] += 1
        else:
            counts["unknown"] += 1
    parts = []
    if any(role == "strategy" for _, role in grouped):
        sentence = f"模型完成{counts['known']}轮策略判断"
        if counts["known"]:
            sentence += f"，其中{counts['candidate']}轮提出候选"
        parts.append(sentence + "。")
    issues = []
    for key, label in (
        ("invalid", "保护金额格式有误"),
        ("local", "本地超时"),
        ("provider", "模型服务返回失败"),
        ("unknown", "提名状态待核实"),
        ("conflict", "策略记录冲突"),
    ):
        if counts[key]:
            issues.append(f"{counts[key]}轮{label}")
    if issues:
        parts.append("另有" + "、".join(issues) + "，均未计入有效提名。")
    reviews = []
    for verdict, label in (("PASS", "通过"), ("REVISE", "需修改"), ("REJECT", "拒绝"), ("DEFER", "暂缓")):
        if verdicts[verdict]:
            reviews.append(f"{label}{verdicts[verdict]}轮")
    if reviews:
        parts.append("独立初审" + "、".join(reviews) + "。初审通过后还需组合、风控和完整计划审核。")
    review_issues = []
    for key, label in (("critic_unknown", "状态待核实"), ("critic_conflict", "记录冲突")):
        if counts[key]:
            review_issues.append(f"{counts[key]}轮{label}")
    if review_issues:
        parts.append("独立初审另有" + "、".join(review_issues) + "。")
    return "".join(parts) if parts else None


_AVAILABILITY_ISSUES = frozenset(
    {
        "WORKSPACE_ROUTING_UNAVAILABLE",
        "TRANSPORT_UNAVAILABLE",
        "LOCAL_TIMEOUT",
        "PROVIDER_UNAVAILABLE",
    }
)


def _daily_evaluation_states(runs: list[dict[str, Any]]) -> dict[str, str]:
    """Run-level display only; never infer network status or change domain verdicts.

    Completed strategy/rule evidence precedes downstream unavailability. Only
    unavailable main-selection/strategy can establish an unassessed main path.
    Existing optional-role or full-plan failures do not erase earlier decisions.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        grouped.setdefault(str(run["run_id"]), []).append(run)
    states = {}
    fields = (
        "status",
        "failure_code",
        "validation_code",
        "provider_status",
        "provider_timed_out",
        "deadline_exceeded",
        "timeout_classification",
        "availability_issue",
        "decision",
        "strategy_requested",
        "provider_failure_code",
        "roles_empty",
    )
    for run_id, copies in grouped.items():
        roles: dict[str, set[tuple[str | bool | None, ...]]] = {}
        results = [a for run in copies for a in run.get("results", []) if isinstance(a, dict)]
        for run in copies:
            for call in run.get("calls", []):
                if not isinstance(call, dict) or call.get("implementation_kind") != "LLM_PROVIDER":
                    continue
                role = call.get("task_key")
                if role not in ("main_select", "strategy", "main_synthesize"):
                    continue
                signature = tuple(
                    v if isinstance(v, (str, bool)) or v is None else "INVALID_FIELD"
                    for field in fields
                    for v in (call.get(field),)
                )
                roles.setdefault(role, set()).add(signature)
        completed = any(
            a.get("candidate_ready") is True
            or (
                _bar_gate(a) == "no_trade"
                or a.get("rule_version") in _ENTRY_RULES
                and not a.get("rule_input_failure")
                and (
                    isinstance(a.get("rule_candidate"), dict)
                    and bool(a["rule_candidate"])
                    or a.get("long_check") == a.get("short_check") == "NO_CANDIDATE"
                )
            )
            for a in results
        )
        unavailable = False
        successful_main: dict[str, tuple[str | bool | None, str | bool | None, str | bool | None]] = {}
        for role, signatures in roles.items():
            if len(signatures) != 1:
                continue
            (
                status,
                failure,
                validation,
                provider,
                timed_out,
                deadline,
                timeout,
                issue,
                decision,
                requested,
                provider_failure,
                roles_empty,
            ) = next(iter(signatures))
            success = (
                status == "COMPLETED"
                and failure in (None, "")
                and validation in (None, "")
                and provider == "completed"
                and timed_out is False
                and deadline in (None, False)
                and timeout is None
                and issue is None
                and provider_failure is None
                and decision in ("NO_TRADE", "DEFER", "CANDIDATE")
            )
            if success:
                if role == "strategy":
                    completed = True
                else:
                    successful_main[role] = (decision, requested, roles_empty)
            non_connection = (
                failure in _PROVIDER_VALIDATION_FAILURES or provider_failure in _NON_CONNECTION_PROVIDER_ERRORS
            )
            known_issue = not non_connection and isinstance(issue, str) and issue in _AVAILABILITY_ISSUES
            legacy_issue = (
                not non_connection
                and issue is None
                and validation in (None, "")
                and bool(failure)
                and (timeout == "LOCAL_TRANSPORT_TIMER" or provider == "failed")
            )
            if status in ("DEFERRED", "FAILED") and validation in (None, "") and (known_issue or legacy_issue):
                unavailable = True
        if (
            "strategy" not in roles
            and successful_main.get("main_select", (None, None))[1] is False
            and successful_main.get("main_select", (None, None))[0] in ("NO_TRADE", "DEFER")
            and successful_main.get("main_synthesize", (None, None))[0] in ("NO_TRADE", "DEFER")
            and any(
                a.get("decision") in ("NO_TRADE", "DEFER")
                and not a.get("failure_code")
                and a.get("evaluation_status") != "NOT_EVALUATED"
                for a in results
            )
        ):
            completed = True
        selection = successful_main.get("main_select", (None, None, None))
        only_selection_calls = all(
            isinstance(call, dict) and call.get("task_key") == "main_select"
            for run in copies
            for call in run.get("calls", [])
        )
        if (
            selection[0] in ("NO_TRADE", "DEFER")
            and selection[1] is False
            and selection[2] is True
            and only_selection_calls
            and bool(results)
            and all(
                a.get("decision") == selection[0]
                and not a.get("failure_code")
                and a.get("evaluation_status") != "NOT_EVALUATED"
                for a in results
            )
        ):
            completed = True
        no_calls = not any(run.get("calls") for run in copies)
        held = no_calls and any(_bar_gate(a) == "held" for a in results)
        closed = no_calls and any(
            a.get("failure_code") == "OPERATOR_NEW_OPEN_WATCH_WINDOW_CLOSED" or _bar_gate(a) == "closed"
            for a in results
        )
        data = no_calls and any(
            a.get("failure_code") in ("RECOVERY_STRATEGY_DATA_BLOCKED", "EXPIRED_OR_NO_SOURCE")
            or _bar_gate(a) == "data"
            or isinstance(a.get("data_gaps"), list)
            and bool(a["data_gaps"])
            for a in results
        )
        states[run_id] = (
            "completed"
            if completed
            else "unavailable"
            if unavailable
            else "held"
            if held
            else "closed"
            if closed
            else "data"
            if data
            else "unknown"
        )
    return states


def _daily_kind(run: dict[str, Any], states: dict[str, str]) -> str:
    state = states[str(run["run_id"])]
    if state in ("unavailable", "closed", "data", "held"):
        return state
    if state == "unknown" and any(a.get("evaluation_status") == "NOT_EVALUATED" for a in run["results"]):
        return "not_evaluated"
    kind = _activity_kind(run)
    if state == "completed" and kind == "model":
        return "completed_partial"
    if state == "completed" and kind == "incomplete":
        return "completed_pending"
    return kind


def daily_activity_text(runs: list[dict[str, Any]], instruments: tuple[str, ...], source_ref: str) -> str:
    """One bounded line per contract, using the same committed fact categories."""
    if not runs:
        raise ValueError("ACTUAL_TERMINAL_MAIN_ACTIVITY_REQUIRED")
    orders = {o for r in runs for o in r["orders"]}
    fills = {f for r in runs for f in r["fills"]}
    dates = sorted(_activity_time(r).astimezone(ZoneInfo("Asia/Shanghai")) for r in runs)
    states = _daily_evaluation_states(runs)
    normal = sum(state == "completed" for state in states.values())
    unavailable = sum(state == "unavailable" for state in states.values())
    unknown = sum(state == "unknown" for state in states.values())
    data_count = sum(state == "data" for state in states.values())
    closed = sum(state == "closed" for state in states.values())
    held = sum(state == "held" for state in states.values())
    held_text = f"策略未获准入{held}轮，" if held else ""
    raw_candidates = sum(any(isinstance(a.get("rule_candidate"), dict) for a in r["results"]) for r in runs)
    reviewed_candidates = sum(any(a.get("candidate_ready") is True for a in r["results"]) for r in runs)
    lines = [
        "Main 每日合并简报（仅研究与模拟）",
        f"新增流程{len(states)}轮，其中完成判断{normal}轮，模型调用超时或服务不可用{unavailable}轮，资料不足{data_count}轮，非开仓时段{closed}轮，{held_text}其他待核实{unknown}轮。关联模拟订单{len(orders)}笔、成交{len(fills)}笔。",
        f"已记录规则触发候选{raw_candidates}轮；评审后可推进候选{reviewed_candidates}轮。",
        "分析结束时间："
        + dates[0].strftime("%m月%d日 %H:%M")
        + "—"
        + dates[-1].strftime("%m月%d日 %H:%M")
        + "（北京时间）",
    ]
    nomination = _nomination_summary([r for r in runs if r["instrument"] in instruments])
    if nomination:
        lines.append(nomination)
    labels = dict(
        held="策略未获准入",
        unavailable="模型调用超时或服务不可用",
        closed="非开仓时段",
        not_evaluated="尚未评估",
        completed_partial="判断已完成，其他环节异常",
        completed_pending="判断已完成，流程结论待核实",
        execution="进入模拟执行",
        no_trade="不交易",
        defer="暂缓",
        model="模型异常",
        data="资料不足",
        incomplete="结论待核实",
    )
    for instrument in instruments:
        scoped = [r for r in runs if r["instrument"] == instrument]
        if not scoped:
            continue
        unique = {str(r["run_id"]): r for r in scoped}
        counts = {kind: sum(_daily_kind(r, states) == kind for r in unique.values()) for kind in labels}
        detail = "、".join(f"{labels[kind]}{count}轮" for kind, count in counts.items() if count)
        lines.append(f"{instrument}：{detail}。")
    lines.append("范围为上次简报后新增已结束分析；夜盘计入下一次。具体判断可私聊查询。")
    return "\n".join(lines)


class FeishuMainActivityProjector:
    def __init__(
        self,
        source_engine: Engine,
        queue_engine: Engine,
        config: dict[str, Any],
        conversation_id: str,
        *,
        bootstrap_since: datetime | None = None,
        minimum_interval_seconds: int = 3600,
        daily_recap_at: tuple[int, int] | None = None,
    ) -> None:
        self.instruments = validate_config(config)
        if type(minimum_interval_seconds) is not int or minimum_interval_seconds < 3600:
            raise ValueError("ACTIVITY_INTERVAL_AT_LEAST_ONE_HOUR")
        if daily_recap_at is not None and (
            not isinstance(daily_recap_at, tuple)
            or len(daily_recap_at) != 2
            or any(type(v) is not int for v in daily_recap_at)
            or not 0 <= daily_recap_at[0] <= 23
            or not 0 <= daily_recap_at[1] <= 59
        ):
            raise ValueError("DAILY_RECAP_LOCAL_HOUR_MINUTE_REQUIRED")
        self.daily_recap_at = daily_recap_at
        self.bootstrap_since = _aware(bootstrap_since) if bootstrap_since is not None else None
        self.interval = timedelta(seconds=minimum_interval_seconds)
        self.key = "activity:" + binding_key(config, conversation_id)
        self.source_engine, self.queue_engine = source_engine, queue_engine
        self.config, self.conversation_id = dict(config), conversation_id
        self.store = PostgresGatewayStore(queue_engine)

    def run_once(self) -> int:
        with self.queue_engine.begin() as q:
            q.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": "feishu-push:" + self.key}
            )
            row = (
                q.execute(
                    text("SELECT state FROM fao.feishu_main_push_state WHERE binding_key=:key FOR UPDATE"),
                    {"key": self.key},
                )
                .mappings()
                .one_or_none()
            )
            now = _aware(q.execute(text("SELECT clock_timestamp()")).scalar_one())
            previous = row["state"] if row else None
            if previous is not None:
                if previous.get("version") != 1:
                    raise ValueError("UNSUPPORTED_ACTIVITY_STATE")
                if self.daily_recap_at is None:
                    if now - datetime.fromisoformat(previous["last_sent_at"]) < self.interval:
                        return 0
            local_now = now.astimezone(ZoneInfo("Asia/Shanghai"))
            recap_date = local_now.date().isoformat()
            if self.daily_recap_at is not None and (
                (local_now.hour, local_now.minute) < self.daily_recap_at
                or (previous is not None and previous.get("last_recap_date") == recap_date)
            ):
                # Bootstrap still records a silent metadata baseline before the
                # first due time. Existing cursors stay untouched until due.
                if previous is not None or self.bootstrap_since is not None:
                    return 0
            # Without explicit catch-up, first install is metadata-only baseline.
            detail_since = self.bootstrap_since if previous is None else None
            sources = activity_sources(
                self.source_engine,
                self.config,
                seen_run_ids=tuple(previous["seen"] if previous else ()),
                details_since=detail_since,
                include_details=previous is not None or self.bootstrap_since is not None,
            )
            if self.daily_recap_at is not None:
                cutoff = local_now.replace(
                    hour=self.daily_recap_at[0], minute=self.daily_recap_at[1], second=0, microsecond=0
                )
                # A delayed restart must not consume tonight's records into
                # today's recap; leave those identities unseen for tomorrow.
                sources = [r for r in sources if _activity_time(r) <= cutoff]
            eligible = [r for r in sources if "calls" in r]
            if previous is not None and not eligible:
                return 0
            state: dict[str, Any] = dict(
                version=1,
                seen=sorted(set(previous["seen"] if previous else ()) | {r["run_id"] for r in sources}),
                last_sent_at=now.isoformat(),
            )
            if eligible:
                if self.daily_recap_at is not None:
                    state["last_recap_date"] = recap_date
                ref = "main-activity:" + digest([self.key, sorted(r["run_id"] for r in eligible)])
                state["last_digest"] = dict(
                    source_ref=ref, run_ids=sorted(r["run_id"] for r in eligible), generated_at=now.isoformat()
                )
                self.store.enqueue_notification(
                    OutboundNotification(
                        "feishu",
                        self.conversation_id,
                        "INFO",
                        (daily_activity_text if self.daily_recap_at is not None else activity_text)(
                            eligible, self.instruments, ref
                        ),
                        "feishu-main:" + ref,
                    ),
                    connection=q,
                )
            q.execute(
                text("""INSERT INTO fao.feishu_main_push_state
                (binding_key,account_id,decision_scope,conversation_id,state,updated_at)
                VALUES (:key,CAST(:account AS uuid),:scope,:conversation,CAST(:state AS jsonb),clock_timestamp())
                ON CONFLICT(binding_key) DO UPDATE SET state=EXCLUDED.state,updated_at=EXCLUDED.updated_at"""),
                dict(
                    key=self.key,
                    account=self.config["account_id"].removeprefix("simulation_account_"),
                    scope=self.config["decision_scope"],
                    conversation=self.conversation_id,
                    state=json.dumps(state, ensure_ascii=False, allow_nan=False),
                ),
            )
            return int(bool(eligible))
