"""Prospective LH/I research registration and retained-event coverage diagnostic.

This deliberately has no backtest implementation, trading or persistence authority.
The six legacy rounds motivate a future test; they cannot validate this hypothesis.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from futures_agent_os.learning_review.arch_learning import digest

CONTRACT = "lh-i-persistence-followup/v1"
FREEZE_MODE = "LH_I_RESEARCH_FREEZE"
RESULT_MODE = "LH_I_RESEARCH_COVERAGE_RESULT"
SCOPE = "main-lh-i-simulation"
INSTRUMENTS = frozenset({"DCE.LH2701", "DCE.I2701"})
GAPS = (
    "COMPLETE_SELECTED_AND_UNSELECTED_DECISION_OBSERVATIONS_ABSENT",
    "CONTINUOUS_ELIGIBLE_EXIT_QUOTE_PATH_ABSENT",
    "UNTOUCHED_POST_FREEZE_SAMPLE_ABSENT",
    "REGISTERED_INTRADAY_COUNTERFACTUAL_REPLAYER_ABSENT",
)


def aware(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("research timestamp must be aware")
    return result


def freeze_followup(
    reviews: list[dict[str, Any]], *, frozen_at: str, source_manifest: dict[str, Any]
) -> dict[str, Any]:
    """Register one contract from actual published legacy reviews, before assessment."""
    cutoff = aware(frozen_at)
    if len(reviews) != 3:
        raise ValueError("followup requires three closed legacy rounds per contract")
    accounts = {item["account_id"] for item in reviews}
    instruments = {item["instrument"] for item in reviews}
    if len(accounts) != 1 or len(instruments) != 1 or not instruments <= INSTRUMENTS:
        raise ValueError("followup account/instrument scope differs")
    for item in reviews:
        if (
            item["decision_scope"] != SCOPE
            or item["source_decision_scope"] != "maint003-live-pilot"
            or not item["source_episode_key"].startswith("maint003:")
            or item["source_sha256"] != digest(item["facts"])
            or aware(item["recorded_at"]) > cutoff
        ):
            raise ValueError("followup requires available intact legacy owner reviews")
    if len({item["source_episode_key"] for item in reviews}) != 3:
        raise ValueError("followup requires distinct rounds")
    if source_manifest.get("coverage_kind") != "SELECTED_EVENTS_ONLY":
        raise ValueError("this diagnostic supports selected-event manifests only")
    body = {
        "contract": CONTRACT,
        "account_id": next(iter(accounts)),
        "instrument": next(iter(instruments)),
        "decision_scope": SCOPE,
        "source_decision_scope": "maint003-live-pilot",
        "frozen_at": frozen_at,
        "development_review_refs": sorted(item["review_ref"] for item in reviews),
        "development_episode_keys": sorted(item["source_episode_key"] for item in reviews),
        "source_manifest": deepcopy(source_manifest),
        "source_manifest_sha256": digest(source_manifest),
        "hypothesis": {
            "statement": "Requiring two consecutive same-direction 60-second observations with absolute bid/ask size imbalance >=0.20 improves net return per baseline opportunity over the original single-observation rule.",
            "imbalance": "(bid_size-ask_size)/(bid_size+ask_size)",
            "candidate": "At the second consecutive eligible same-side observation, enter at the next eligible executable quote; missing observations or a session break reset persistence.",
            "control": "Single eligible observation with absolute imbalance >=0.20, same next-quote entry convention.",
            "execution": "Each contract is researched separately with one candidate and one control simulated account, each with at most one total one-lot position. Identical version-frozen original pilot protective-exit rules; no substitution of stop price for executable exit quote. This is not a shared-account portfolio test.",
            "owner_rule_parameters": {
                "strategy_ref": "tqsdk-q4-imbalance-v1",
                "stop_ticks": 2,
                "stop_anchor": "Decision observation ask for LONG or bid for SHORT, minus/plus two rule-valid ticks; anchor remains the decision quote even when next-quote entry differs.",
                "max_snapshot_age_seconds": 30,
                "entry_expiry_seconds": 30,
                "take_profit": None,
                "time_exit": None,
                "exit_trigger": "Owner market_price <= recorded stop for LONG or >= stop for SHORT; first eligible bid/ask executable exit and available depth, following frozen persistent owner code.",
                "sample_end": "Stop new entries after sample end; retain already open positions until normal protection closes them; unclosed positions leave NEED_MORE_DATA.",
            },
            "observation_clock": "UTC minute boundaries within the exact-contract source trading calendar/session; use latest eligible observation at or before each boundary, at most 30 seconds old. No quote means missing observation. Session boundary resets persistence.",
            "opportunity_and_ordering": "For this contract, control opportunities are control-arm accepted entries while flat. Candidate and control accounts each allow one total position. Process timestamp order, ties by source sequence. Candidate numerator is all candidate-arm net PnL over the same calendar sample; denominator is control opportunity count, including skipped candidate entries.",
            "costs": {
                "DCE.LH2701": "0.0002 per side",
                "DCE.I2701": "0.0001 per side",
                "stress": "2x fees; executable bid/ask spread included",
            },
            "primary_metric": "candidate minus control aggregate net PnL divided by baseline opportunities; skipped candidate opportunities contribute zero candidate PnL",
            "future_sample": "Asia/Shanghai timezone. Use the first 20 complete exchange trading dates whose earliest applicable session starts strictly after freeze; include all pinned exact-contract day/night session windows belonging to each trading date, including prior civil-date night trading. If either contract has fewer than 30 control accepted-entry opportunities, extend by whole trading dates without interim tuning, to at most 60 complete trading dates; remaining shortfall is NEED_MORE_DATA. Pin exact start/end instants and calendar/rules/data versions before any future replay; absent versions block execution.",
            "falsifier": "Difference <=0 under 2x fees, or candidate maximum drawdown exceeds control, in either contract rejects support for the combined hypothesis.",
            "development_data_use": "Six original rounds are post-hoc motivation only; excluded from future evaluation.",
        },
        "status": "FROZEN_RESEARCH_REQUEST",
        "strategy_backtest_completed": False,
        "activation_allowed": False,
        "qualification_changed": False,
    }
    return {**body, "freeze_sha256": digest(body)}


def assess_coverage(frozen: dict[str, Any], *, assessed_at: str) -> dict[str, Any]:
    """Replayable dataset-sufficiency experiment, never a strategy return test."""
    body = {key: value for key, value in frozen.items() if key != "freeze_sha256"}
    if frozen.get("contract") != CONTRACT or digest(body) != frozen.get("freeze_sha256"):
        raise ValueError("frozen research differs")
    if aware(assessed_at) <= aware(frozen["frozen_at"]):
        raise ValueError("coverage execution must follow freeze publication")
    manifest = frozen["source_manifest"]
    if manifest.get("coverage_kind") != "SELECTED_EVENTS_ONLY" or digest(manifest) != frozen["source_manifest_sha256"]:
        raise ValueError("coverage source differs")
    result = {
        "contract": CONTRACT,
        "account_id": frozen["account_id"],
        "instrument": frozen["instrument"],
        "decision_scope": frozen["decision_scope"],
        "freeze_sha256": frozen["freeze_sha256"],
        "assessed_at": assessed_at,
        "experiment_kind": "RETAINED_EVENT_DATA_SUFFICIENCY",
        "verdict": "NEED_MORE_DATA",
        "data_gaps": list(GAPS),
        "observed_manifest_sha256": frozen["source_manifest_sha256"],
        "development_closed_rounds": 3,
        "tested_future_opportunities": 0,
        "strategy_backtest_completed": False,
        "hypothesis_supported": False,
        "activation_allowed": False,
        "qualification_changed": False,
        "interpretation": "Selected event retention cannot reconstruct the opportunity denominator, persistence control or first eligible stop-crossing quote. No return, OOS or causal performance verdict is available. This result requests data and an intraday replayer; it does not authorize collection or deployment.",
    }
    return {**result, "result_sha256": digest(result)}
