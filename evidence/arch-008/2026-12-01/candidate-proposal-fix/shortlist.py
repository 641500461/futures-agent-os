"""Unactivated, offline advisory hypothesis; not a strategy backtest or order path.

Rule structural-range-reversal/1 was specified before its first archive evaluation.
No parameter selection or observed future quote is used to construct a setup.
Run from repository root: .venv/bin/python <this file>
"""

from __future__ import annotations
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "candidate-replay"))
from economics import fee  # noqa: E402 - sibling evidence directory added above
from pork_path_check import observations, quote_after  # noqa: E402 - sibling evidence directory added above

VERSION = "structural-range-reversal/1"
INPUT = Path(".runtime/candidate-replay-20261201/frozen.json")
INSTRUMENT = "DCE.LH2701"


def dt(v):
    return datetime.fromisoformat(v)


def eligible(s, duration):
    series = s["research_bar_series"][str(duration)]
    if not series["research_bar_decision_eligible"]:
        return []
    cutoff, start, end = map(dt, (s["snapshot_at"], s["phase_start"], s["phase_end"]))
    bars = []
    for b in series["research_bars"]:
        # Publication/ingestion are actual availability constraints, not just bar end.
        if not (start <= dt(b["start"]) < dt(b["end"]) <= min(cutoff, end)):
            continue
        if any(dt(b[k]) > cutoff for k in ("available_at", "ingested_at", "published_at")):
            continue
        if b["phase_start"] != s["phase_start"] or b["phase_end"] != s["phase_end"]:
            continue
        o, h, low, c = map(D, (b["open"], b["high"], b["low"], b["close"]))
        if 0 < low <= min(o, c) <= max(o, c) <= h:
            bars.append(b)
    return sorted(bars, key=lambda b: b["end"])


def net(params, entry, exit_, direction, stress=1):
    tick, mult = D(params["tick_size"]), D(params["multiplier"])
    sign = D(1) if direction == "LONG" else D(-1)
    e, x = entry + sign * stress * tick, exit_ - sign * stress * tick
    fees = fee(params["fees"]["open"], e, mult) + fee(params["fees"]["close_today"], x, mult)
    return sign * (x - e) * mult - fees


def generate(run):
    s = run["snapshot"]
    base = dict(
        run_id=run["run_id"],
        snapshot_sha256=run["snapshot_sha256"],
        as_of=s["snapshot_at"],
        original_candidate_ready=bool((run.get("result") or {}).get("candidate_ready")),
        setups=[],
    )
    if (run.get("result") or {}).get("strategy_data_assessment", {}).get("status") != "DATA_SUFFICIENT":
        return dict(base, skipped="ORIGINAL_DATA_CONTRACT_NOT_SUFFICIENT")
    one, five = eligible(s, 60), eligible(s, 300)
    if not one or len(five) < 5:
        return dict(base, skipped="MISSING_ELIGIBLE_COMPLETED_1M_OR_FIVE_5M_BARS")
    cutoff = dt(s["snapshot_at"])
    # Fixed max age one bar plus publication grace; 5m envelope only within phase.
    if (cutoff - dt(one[-1]["end"])).total_seconds() > 120 or (cutoff - dt(five[-1]["end"])).total_seconds() > 360:
        return dict(base, skipped="STALE_COMPLETED_BAR")
    governed = s["proposal_reference_inputs"]["governed_simulation"]
    if governed["calculation_status"] != "AVAILABLE_REFERENCE_ESTIMATE":
        return dict(base, skipped="NO_GOVERNED_COST")
    binding, q = governed["rule_binding"], s["quote_records"][0]
    assert binding["instrument"] == s["instrument"] == INSTRUMENT
    assert binding["snapshot_sha256"] == q["snapshot_sha256"]
    p = binding["parameters"]
    tick, mult = D(p["tick_size"]), D(p["multiplier"])
    bid, ask = D(q["bid_price"]), D(q["ask_price"])
    if (cutoff - dt(q["event_time"])).total_seconds() > s["max_quote_age_seconds"] or dt(q["available_time"]) > cutoff:
        return dict(base, skipped="STALE_OR_FUTURE_QUOTE")
    assert ask >= bid > 0 and min(D(q["bid_size"]), D(q["ask_size"])) >= 1
    if any(D(b[k]) % tick for b in one[-1:] + five[-12:] for k in ("open", "high", "low", "close")):
        return dict(base, skipped="NON_TICK_BAR")
    last, envelope = one[-1], five[-12:]
    cap = min(D(s["risk_facts"]["available_risk"]), D(s["risk_facts"]["limits"]["single_request_cap"]))
    if D(s["risk_facts"]["limits"]["max_quantity"]) < 1:
        return dict(base, skipped="NO_ONE_LOT_CAPACITY")
    expiry = min(cutoff + timedelta(minutes=5), dt(s["phase_end"]))
    if expiry <= cutoff:
        return dict(base, skipped="PHASE_ENDED")
    for direction in ("LONG", "SHORT"):
        long = direction == "LONG"
        sign = D(1) if long else D(-1)
        trigger = D(last["high" if long else "low"]) + sign * tick
        stop = D(last["low" if long else "high"]) - sign * tick
        target = max(D(b["high"]) for b in envelope) if long else min(D(b["low"]) for b in envelope)
        # Trigger is executable exit-side quote; conservative maximum entry includes
        # the spread observed now. Spread widening/gaps invalidate instead of chase.
        max_entry = trigger + sign * (ask - bid)
        risk = -net(p, max_entry, stop, direction)
        reward = net(p, max_entry, target, direction)
        missed = bid >= trigger if long else ask <= trigger
        blockers = []
        if missed:
            blockers.append("TRIGGER_ALREADY_PASSED_AT_DECISION_NO_CHASING")
        if sign * (target - max_entry) <= 0:
            blockers.append("NO_OBSERVED_TARGET_BEYOND_ENTRY")
        if reward <= 0:
            blockers.append("TARGET_DOES_NOT_COVER_STRESSED_COSTS")
        if risk <= 0 or risk > cap:
            blockers.append("STRUCTURAL_STOP_EXCEEDS_RESEARCH_RISK_CAP")
        base["setups"].append(
            dict(
                direction=direction,
                status="REJECTED" if blockers else "CONDITIONAL_WATCH",
                blockers=blockers,
                trigger=str(trigger),
                trigger_condition=("fresh bid >= trigger" if long else "fresh ask <= trigger"),
                maximum_entry_price=str(max_entry),
                observed_bid=str(bid),
                observed_ask=str(ask),
                stop=str(stop),
                target=str(target),
                risk_cap_cny=str(cap),
                estimated_stressed_stop_loss_cny=str(risk),
                estimated_stressed_target_net_cny=str(reward),
                net_reward_to_risk=str(reward / risk) if risk > 0 else None,
                gross_stop_distance_cny=str(abs(max_entry - stop) * mult),
                estimated_target_fees_cny=str(
                    fee(p["fees"]["open"], max_entry + sign * tick, mult)
                    + fee(p["fees"]["close_today"], target - sign * tick, mult)
                ),
                additional_slippage_cny=str(2 * tick * mult),
                quantity="1",
                expires_at=expiry.isoformat(),
                invalidation="Stop crossed before confirmation; expiry; fresh spread wider than observed; price gaps beyond entry limit; changed costs/risk/phase. Re-read canonical owners before any proposal.",
                missing_evidence=[
                    "future fresh trigger confirmation",
                    "independent thesis/risk/portfolio/critic review",
                    "current canonical owner admission",
                    "prospective unselected outcome evaluation",
                ],
                last_bar=dict(last),
                envelope_refs=[
                    dict(
                        start=b["start"],
                        end=b["end"],
                        high=b["high"],
                        low=b["low"],
                        manifest_sha256=b["manifest_sha256"],
                    )
                    for b in envelope
                ],
                rule_sha256=binding["rule_sha256"],
                execution_authority=False,
                candidate_ready=False,
            )
        )
    return base


def sensitivity(frozen, rows):
    # This is a hypothetical fixed-time price mark from the exact saved quote
    # sample, never a triggered fill, stop-path, or feasible strategy return.
    runs = [r for r in frozen["runs"] if r["instrument"] == INSTRUMENT]
    book = observations(runs)
    out = []
    for run, row in zip(runs, rows):
        s = run["snapshot"]
        records = book[(s["phase_start"], s["phase_end"])]
        times = [r[0][0] for r in records]
        params = s["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]
        for setup in row["setups"]:
            if setup["status"] != "CONDITIONAL_WATCH":
                continue
            marks = {}
            for minutes in (5, 10, 15):
                sample = quote_after(times, records, dt(s["snapshot_at"]) + timedelta(minutes=minutes))
                if sample:
                    price = sample[1][0 if setup["direction"] == "LONG" else 1]
                    marks[str(minutes)] = dict(
                        quote_at=sample[0][0].isoformat(),
                        exit_side_quote=str(price),
                        hypothetical_entry_assumed=setup["maximum_entry_price"],
                        assumed_entry_to_sample_net_cny=str(
                            net(params, D(setup["maximum_entry_price"]), price, setup["direction"])
                        ),
                    )
            out.append(
                dict(
                    run_id=run["run_id"],
                    direction=setup["direction"],
                    marks=marks,
                    semantics="Hypothetical entry price assumption only. Trigger may never occur; expired setup and unknown stop path ignored; not fills, strategy PnL, or validation.",
                )
            )
    return out


def trigger_witnesses(frozen, rows):
    """Observed quote-level conditions only; unsampled path remains unknown."""
    runs = [r for r in frozen["runs"] if r["instrument"] == INSTRUMENT]
    book = observations(runs)
    results = []
    for run, row in zip(runs, rows):
        snap = run["snapshot"]
        for setup in row["setups"]:
            if setup["status"] != "CONDITIONAL_WATCH":
                continue
            expiry, cutoff = dt(setup["expires_at"]), dt(snap["snapshot_at"])
            long = setup["direction"] == "LONG"
            trigger, stop, limit = (D(setup[k]) for k in ("trigger", "stop", "maximum_entry_price"))
            spread = D(setup["observed_ask"]) - D(setup["observed_bid"])
            result = dict(
                run_id=run["run_id"],
                direction=setup["direction"],
                status="NO_STORED_TRIGGER_WITNESS",
                observations_checked=0,
                complete_path=False,
                execution_authority=False,
                limitation="Observed sample predicate only; unsampled pre-trigger stop/spread breach may invalidate. No fills or full-path validity established.",
            )
            previous = cutoff
            gaps = []
            for sample in book[(snap["phase_start"], snap["phase_end"])]:
                (observed, event, digest), (bid, ask) = sample
                if observed <= cutoff or observed > expiry:
                    continue
                result["observations_checked"] += 1
                gaps.append(str((observed - previous).total_seconds()))
                previous = observed
                if event <= cutoff or (observed - event).total_seconds() > snap["max_quote_age_seconds"]:
                    continue
                invalid = (
                    "OBSERVED_STOP_BEFORE_TRIGGER"
                    if (bid <= stop if long else ask >= stop)
                    else "OBSERVED_SPREAD_WIDENING"
                    if ask - bid > spread
                    else None
                )
                crossed = bid >= trigger if long else ask <= trigger
                if crossed and (ask > limit if long else bid < limit):
                    invalid = "OBSERVED_GAP_BEYOND_ENTRY_LIMIT"
                if invalid or crossed:
                    result.update(
                        status=invalid or "OBSERVED_TRIGGER_WITHIN_ENTRY_LIMIT",
                        witness=dict(
                            as_of=observed.isoformat(),
                            event_time=event.isoformat(),
                            observation_sha256=digest,
                            bid=str(bid),
                            ask=str(ask),
                        ),
                    )
                    break
            result["max_observed_sample_gap_seconds"] = str(max(map(D, gaps))) if gaps else None
            result["remaining_expiry_gap_seconds"] = str((expiry - previous).total_seconds())
            results.append(result)
    return results


def audit(frozen):
    rows = [generate(r) for r in frozen["runs"] if r["instrument"] == INSTRUMENT]
    setups = [x for r in rows for x in r["setups"]]
    watches = [x for x in setups if x["status"] == "CONDITIONAL_WATCH"]
    return dict(
        version=VERSION,
        execution_authority=False,
        activated=False,
        implementation=dict(
            routed_model="gpt-6.1-sol",
            routed_reasoning_effort="medium",
            actual_model="NOT_EXPOSED",
            actual_reasoning_effort="NOT_EXPOSED",
        ),
        rule=dict(
            envelope_max_5m_bars=12,
            minimum_5m_bars=5,
            trigger_buffer_ticks=1,
            stop_buffer_ticks=1,
            stress_adverse_ticks_each_leg=1,
            expiry_minutes=5,
            cost_offset="close_today",
            rejection_candle_required=False,
            confirmation="Future executable-side breakout of last completed 1m bar; hypothesis that rejection continues toward prior 5m range edge; not a direction prediction",
        ),
        limitations=[
            "Post-hoc newly invented hypothesis on previously inspected archive; no out-of-sample evidence.",
            "Cost-feasible conditional watch is weaker than a Strategy CANDIDATE; counts are not comparable trade counts.",
            "No calibration of win probability or expected value; positive target payoff is not positive expectancy.",
            "Sparse stored quotes cannot establish stops, fills, ordering, depth, or full opportunity coverage.",
        ],
        summary=dict(
            frozen_lh_runs=len(rows),
            original_candidate_ready=sum(r["original_candidate_ready"] for r in rows),
            conditional_watch_setups=len(watches),
            runs_with_conditional_watch=sum(any(x["status"] == "CONDITIONAL_WATCH" for x in r["setups"]) for r in rows),
            watch_directions=dict(Counter(x["direction"] for x in watches)),
            skipped=dict(Counter(r["skipped"] for r in rows if "skipped" in r)),
            rejected_reasons=dict(Counter(v for x in setups for v in x["blockers"])),
            new_candidate_ready=0,
        ),
        rows=rows,
        stored_sample_sensitivity=sensitivity(frozen, rows),
        trigger_witnesses=trigger_witnesses(frozen, rows),
        fixed_cost_sensitivity=[
            dict(
                adverse_ticks_each_leg=n,
                same_watch_set_positive_target=sum(
                    net(
                        r["snapshot"]["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"],
                        D(x["maximum_entry_price"]),
                        D(x["target"]),
                        x["direction"],
                        n,
                    )
                    > 0
                    for r, row in zip([r for r in frozen["runs"] if r["instrument"] == INSTRUMENT], rows)
                    for x in row["setups"]
                    if x["status"] == "CONDITIONAL_WATCH"
                ),
            )
            for n in (0, 1, 2)
        ],
    )


if __name__ == "__main__":
    raw = INPUT.read_bytes()
    result = audit(json.loads(raw))
    result["input_sha256"] = hashlib.sha256(raw).hexdigest()
    path = HERE / "shortlist.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
