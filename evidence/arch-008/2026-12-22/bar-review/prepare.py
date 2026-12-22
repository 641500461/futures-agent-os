"""Prepare or verify a detached ten-instrument policy. No deployment, approvals or provider."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime
import json
from pathlib import Path

from futures_agent_os.agent_orchestration import bar_review as review, bar_screen
from futures_agent_os.agent_orchestration.arch_experts import ExpertShadowCoordinator
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry
from screen import verified_report, validate_protocol
from stream import HERE, COSTS, PLAN, digest, write_once

BASE = HERE / "scope.json"
STAGED = HERE / "review-policy.json"
INSTANCE = Path(".runtime/maint004/execution-policy.json")


def snapshot_scope():
    raw = json.loads(INSTANCE.read_text())
    if review.enabled(raw) or not review._base_valid(raw):
        raise ValueError("SOURCE_PROFILE_CHANGED")
    header = {
        k: raw[k]
        for k in (
            "mode",
            "registered",
            "policy_ref",
            "version",
            "scope",
            "execution_authority",
            "direct_strategy_instruments",
            "review_budget_mode",
        )
    }
    header["strategy_data_contracts"] = [
        {k: x[k] for k in ("instrument", "decision_scope", "strategy_ref")} for x in raw["strategy_data_contracts"]
    ]
    if (
        set(header["direct_strategy_instruments"]) != review.DIRECT_INSTRUMENTS
        or {x["instrument"] for x in header["strategy_data_contracts"]} != set(COSTS)
        or {x["decision_scope"] for x in header["strategy_data_contracts"]} != {review.SCOPE}
    ):
        raise ValueError("WRONG_SOURCE_UNIVERSE")
    return dict(source_sha256=digest(INSTANCE), profile=header)


def detached(profile, report, result_digest):
    through = report["calendar"][2][-1]
    if (
        report["execution_authority"] is not False
        or through != PLAN["sample"][1]
        or set(report["instruments"]) != set(COSTS)
    ):
        raise ValueError("WRONG_REPORT_SCOPE")
    screens = {}
    for instrument, result in report["instruments"].items():
        history = bar_screen.summary(instrument, result, through)
        if (result["status"] == "RESEARCH_PASS") != bar_screen.qualifies(history, instrument, result["arm"]):
            raise ValueError("SCREEN_AND_REVIEW_ELIGIBILITY_DISAGREE")
        screens[instrument] = {**result, "history": history}
    policy = review.prepare_policy(
        profile,
        screens,
        COSTS,
        evidence_ref="arch008:2026-12-22:bar-results:sha256:" + result_digest,
        approvals={},
    )
    # JSON is also the representation read by both coordinators.
    return json.loads(json.dumps(policy))


def validate(policy):
    if not review.enabled(policy) or policy["execution_authority"] is not False:
        raise ValueError("POLICY_OUT_OF_SCOPE")
    registry = StrategyDataRegistry.from_policy(policy)
    counts = Counter()
    for instrument in COSTS:
        binding = policy[review.KEY]["instruments"][instrument]
        if binding["independent_review_ref"] is not None:
            raise ValueError("UNEXPECTED_APPROVAL")
        # No invented market or owner facts. An incomplete input must stop at
        # the historical qualification/review gate, before any provider turn.
        snapshot = dict(
            instrument=instrument,
            decision_scope=review.SCOPE,
            snapshot_at="2026-12-22T09:10:03+08:00",
            trading_date="2026-12-22",
        )
        contract = review.binding(snapshot, policy)
        evaluation = review.evaluate(snapshot, policy, registry.assess(contract, snapshot))
        reason = (
            "INDEPENDENT_REVIEW_REQUIRED" if binding["screen"] == "RESEARCH_PASS" else "HISTORICAL_SCREEN_NOT_PASSED"
        )
        if evaluation.get("candidate") is not None or evaluation.get("input_failure") != reason:
            raise ValueError("UNEXPECTED_RELEASE")
        counts[reason] += 1
    return dict(counts)


class Disconnected:
    """A replay must not resolve a provider, journal, DB, tool or order port."""

    def __getattr__(self, key):
        raise AssertionError("UNEXPECTED_EXTERNAL_DEPENDENCY")

    def __call__(self, *args, **kwargs):
        raise AssertionError("UNEXPECTED_PROVIDER_ATTEMPT")


def replay_held(coordinator, s, evaluation):
    before = review.digest(s)
    result = coordinator.run(s, datetime.fromisoformat(s["snapshot_at"]), Disconnected(), "isolated:" + before)
    if (
        result.get("decision") != "DEFER"
        or result.get("candidate_ready") is not False
        or result.get("execution_authority") is not False
        or result.get("deterministic_entry") != evaluation
        or result.get("selection_dispatch") != {"status": "NOT_INVOKED", "reason": review.KIND}
        or result.get("traces") != {}
        or result.get("usage", {}).get("new_provider_turns") != 0
        or result.get("side_effects")
        or result.get("failure_code")
        or before != review.digest(s)
    ):
        raise ValueError("UNEXPECTED_COORDINATOR_RELEASE")


def check_retained(policy):
    from retained import snapshots, END

    data = json.loads(Path(".runtime/maint004/installed.json").read_text())
    if data["real_routing_enabled"] is not False:
        raise ValueError("SIMULATION_ONLY")
    registry = StrategyDataRegistry.from_policy(policy)
    coordinator = ExpertShadowCoordinator(Disconnected(), Disconnected(), Disconnected(), policy)
    by_instrument = {i: Counter() for i in COSTS}
    for _, s in snapshots(data["account_id"]):
        if s is None or date.fromisoformat(s["trading_date"]) <= date.fromisoformat(PLAN["sample"][1]):
            continue
        b = review.binding(s, policy)
        evaluation = review.evaluate(s, policy, registry.assess(b, s))
        if evaluation.get("candidate") is not None or evaluation.get("input_failure") not in {
            "HISTORICAL_SCREEN_NOT_PASSED",
            "INDEPENDENT_REVIEW_REQUIRED",
        }:
            raise ValueError("UNEXPECTED_RETAINED_RELEASE")
        replay_held(coordinator, s, evaluation)
        by_instrument[s["instrument"]][evaluation["input_failure"]] += 1
    if not all(by_instrument.values()):
        raise ValueError("POST_STUDY_DAY_MISSING")
    return dict(
        through_exclusive=END,
        after_trading_date=PLAN["sample"][1],
        counts=by_instrument,
        coordinator="ExpertShadowCoordinator.run at source cutoff, disconnected, DEFER only, empty traces, unmodified input",
        policy_sha256=digest(STAGED),
        inputs=sum(sum(c.values()) for c in by_instrument.values()),
        provider_calls=0,
        order_calls=0,
        execution_authority=False,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("scope", "stage", "verify", "compare-installed", "check-retained"))
    args = parser.parse_args()
    validate_protocol()
    if args.step == "scope":
        write_once(BASE, snapshot_scope())
        return
    scope = json.loads(BASE.read_text())
    if args.step == "compare-installed":
        if scope != snapshot_scope():
            raise ValueError("SOURCE_PROFILE_CHANGED")
        print("Source policy unchanged")
        return
    report = verified_report()
    policy = detached(scope["profile"], report, digest(HERE / "results.json"))
    print("Detached only", validate(policy))
    if args.step == "stage":
        write_once(STAGED, policy)
    if json.loads(STAGED.read_text()) != policy:
        raise ValueError("DETACHED_POLICY_DIFFERS")
    if args.step == "check-retained":
        check = check_retained(policy)
        write_once(HERE / "policy-replay.json", check)
        print("Post-study retained inputs", check["inputs"])


if __name__ == "__main__":
    main()
