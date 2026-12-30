"""Compare observed post-Strategy headroom with qualified reviewer durations."""

from collections import Counter
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path


ROOT = Path("evidence/arch-008/2026-12-02/live-main-audit")
OBSERVED = ROOT / "pork-strategy-dispatch.json"
EXPERTS = Path(".runtime/maint004/experts.json")
FULL = Path(".runtime/maint004/full.json")
CURRENT_REVIEWERS = ("pre_trade_critic", "portfolio", "risk_analyst")
FULL_REVIEWERS = ("pre_trade_critic", "portfolio", "risk")
CONTRACT = Path(".runtime/maint004/execution-policy.json")
D = Decimal


def qualification_durations(path, roles):
    profiles = json.loads(path.read_text())["profiles"]
    result = {}
    for role in roles:
        record = profiles[role]["qualification"]
        assert record["status"] == "COMPLETED"
        start = datetime.fromisoformat(record["started_at"])
        end = datetime.fromisoformat(record["finished_at"])
        result[role] = D(str((end - start).total_seconds()))
    return result


def current_cutoff(row):
    return (
        D(row["effective_graph_wall_seconds"])
        + row["graph_provider_dispatch_seconds"]
        - row["nominal_graph_wall_seconds"]
        - row["synthesis_reserve_seconds"]
    )


def review_fit(finish, cutoff, duration):
    return finish + duration <= cutoff


def main():
    policy = json.loads(CONTRACT.read_text())
    assert policy["mode"] == "DETERMINISTIC"
    assert policy["review_budget_mode"] == "BOUNDED_170_WITH_SYNTHESIS_RESERVE"
    assert all(not c["requires_regime"] and not c["requires_research"] for c in policy["strategy_data_contracts"])
    review = qualification_durations(EXPERTS, CURRENT_REVIEWERS)
    full = qualification_durations(FULL, (*FULL_REVIEWERS, "strategy_plan", "main_plan"))
    serial = sum(review.values())
    partial_parallel = max(review["pre_trade_critic"], review["portfolio"]) + review["risk_analyst"]
    full_plan_critical_path = full["strategy_plan"] + max(full[role] for role in FULL_REVIEWERS) + full["main_plan"]
    saved_planning_sensitivity = D("3.021")
    isolated_graph_wall = 215
    isolated_review_endpoint = 165
    review_endpoints = (120, 135, 145, 155, 165)
    observed = json.loads(OBSERVED.read_text(), parse_float=D)
    cases = []
    sensitivity = Counter({str(cutoff): 0 for cutoff in review_endpoints})
    for row in observed["rows"]:
        if row["strategy_status"] != "COMPLETED":
            continue
        cutoff = current_cutoff(row)
        finish = row["strategy_finished_from_graph_start"]
        assert row["strategy_decision"] == "NO_TRADE" and cutoff >= finish
        source_end = min(D(300) - row["graph_start_from_snapshot"], row["phase_end_from_graph_start"])
        for endpoint in review_endpoints:
            sensitivity[str(endpoint)] += review_fit(finish, D(endpoint), serial)
        cases.append(
            dict(
                slot=row["slot"],
                strategy_finished_from_graph_start=finish,
                pre_synthesis_cutoff=cutoff,
                pre_synthesis_seconds_left=cutoff - finish,
                source_seconds_left_after_strategy=source_end - finish,
                source_seconds_left_after_isolated_graph_wall=source_end - isolated_graph_wall,
                isolated_review_endpoint_margin=D(isolated_review_endpoint) - finish - serial,
                serial_extra_seconds_needed=max(D(0), finish + serial - cutoff),
                serial_fit=review_fit(finish, cutoff, serial),
                serial_fit_if_planning_saved_3_021_seconds=review_fit(
                    finish - saved_planning_sensitivity, cutoff, serial
                ),
                parallel_critic_and_portfolio_fit=review_fit(finish, cutoff, partial_parallel),
                parallel_fit_if_planning_saved_3_021_seconds=review_fit(
                    finish - saved_planning_sensitivity,
                    cutoff,
                    partial_parallel,
                ),
            )
        )
    result = dict(
        status="COUNTERFACTUAL_HEADROOM_ONLY",
        run_count=len(cases),
        production_changes=0,
        provider_calls=0,
        source_hashes={
            str(path): sha256(path.read_bytes()).hexdigest() for path in (OBSERVED, EXPERTS, FULL, CONTRACT)
        },
        shadow_role_qualification_seconds=review,
        shadow_serial_qualification_seconds=serial,
        shadow_parallel_critic_and_portfolio_qualification_seconds=partial_parallel,
        separately_qualified_full_phase_role_seconds=full,
        full_phase_qualification_critical_path_seconds=full_plan_critical_path,
        observed_most_post_strategy_headroom=max(row["pre_synthesis_seconds_left"] for row in cases),
        baseline_serial_fit=sum(row["serial_fit"] for row in cases),
        baseline_serial_fit_with_measured_planning_sensitivity=sum(
            row["serial_fit_if_planning_saved_3_021_seconds"] for row in cases
        ),
        baseline_partial_parallel_fit_with_measured_planning_sensitivity=sum(
            row["parallel_fit_if_planning_saved_3_021_seconds"] for row in cases
        ),
        serial_fit_by_hypothetical_review_endpoint_seconds=dict(sensitivity),
        isolated_calibration=dict(
            graph_wall_seconds=isolated_graph_wall,
            review_endpoint_seconds=isolated_review_endpoint,
            smallest_serial_margin_seconds=min(row["isolated_review_endpoint_margin"] for row in cases),
            smallest_post_graph_source_headroom_seconds=min(
                row["source_seconds_left_after_isolated_graph_wall"] for row in cases
            ),
        ),
        limitations=[
            "Observed Strategy responses were NO_TRADE. No actual downstream review or canonical owner decision occurred.",
            "Each review timing is one synthetic profile qualification, with no live dispatch, validation or database overhead.",
            "The endpoint comparison changes one cutoff only and does not establish whole-graph feasibility, plan validity or a release setting.",
            "The three-second saving is a local planning sensitivity, not measured improvement on these old runs.",
        ],
        cases=cases,
    )
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
