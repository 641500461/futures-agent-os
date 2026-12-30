"""Offline, Decimal cost audit; never invents signals, future exits or fills.

Reproduce: .venv/bin/python evidence/arch-008/2026-12-01/candidate-replay/economics.py
Input is root auditor's private, exact-scope frozen history; no database or model calls.
"""

from __future__ import annotations
import hashlib
import json
from collections import Counter
from datetime import datetime
from decimal import Decimal as D, ROUND_CEILING
from pathlib import Path
import sys


def fee(spec, price, multiplier):
    return D(spec["value"]) * (price * multiplier if spec["basis"] == "NOTIONAL_RATE" else D(1))


def audit(frozen):
    rows, missing, excerpts = [], [], []
    comparison_count = 0
    for run in frozen["runs"]:
        snapshot = run.get("snapshot")
        if not snapshot:
            missing.append(dict(run_id=run["run_id"], reason="NO_FROZEN_SNAPSHOT"))
            continue
        governed = snapshot.get("proposal_reference_inputs", {}).get("governed_simulation", {})
        if governed.get("calculation_status") != "AVAILABLE_REFERENCE_ESTIMATE":
            missing.append(
                dict(run_id=run["run_id"], reason=governed.get("calculation_status", "MISSING_GOVERNED_COST"))
            )
            continue
        binding = governed["rule_binding"]
        params = binding["parameters"]
        q = snapshot["quote_records"][0]
        assert binding["snapshot_sha256"] == q["snapshot_sha256"]
        assert binding["instrument"] == run["instrument"] == snapshot["instrument"]
        asof = datetime.fromisoformat(snapshot["snapshot_at"])
        assert datetime.fromisoformat(q["available_time"]) <= asof
        bid, ask, tick, mult = map(D, (q["bid_price"], q["ask_price"], params["tick_size"], params["multiplier"]))
        assert ask >= bid
        spread = (ask - bid) * mult
        stress = 2 * tick * mult
        scenarios = {}
        for direction in ("LONG", "SHORT"):
            entry, exit_ = (ask, bid) if direction == "LONG" else (bid, ask)
            scenarios[direction] = {}
            for offset in ("close_today", "close_yesterday"):
                fees = fee(params["fees"]["open"], entry, mult) + fee(params["fees"][offset], exit_, mult)
                hurdle = spread + fees
                recorded = governed["one_lot_scenarios"][direction]["exit_scenarios"][offset]
                assert D(recorded["round_trip_fees_cny"]) == fees
                assert D(recorded["spread_plus_fees_cny_excluding_slippage"]) == hurdle
                assert D(recorded["break_even_price_move_excluding_slippage"]) == hurdle / mult
                assert D(governed["slippage_sensitivity"]["additional_round_trip_cny_per_lot"]["1"]) == stress
                comparison_count += 4
                # Exact uniform market displacement, assuming constant spread and
                # proportional closing fees at the displaced exit. Not a prediction.
                close_rate = (
                    D(params["fees"][offset]["value"]) if params["fees"][offset]["basis"] == "NOTIONAL_RATE" else D(0)
                )
                denominator = mult * (1 - close_rate if direction == "LONG" else 1 + close_rate)
                move = hurdle / denominator
                entry_stress = entry + tick if direction == "LONG" else entry - tick
                exit_stress = exit_ - tick if direction == "LONG" else exit_ + tick
                stressed_hurdle = (
                    spread
                    + stress
                    + fee(params["fees"]["open"], entry_stress, mult)
                    + fee(params["fees"][offset], exit_stress, mult)
                )
                stressed_move = stressed_hurdle / denominator
                scenarios[direction][offset] = dict(
                    round_trip_fees_cny=str(fees),
                    spread_plus_fees_cny=str(hurdle),
                    recorded_linear_price_move=str(hurdle / mult),
                    additional_one_adverse_tick_each_leg_cny=str(stress),
                    stressed_flat_price_loss_cny=str(stressed_hurdle),
                    exact_uniform_quote_displacement_break_even=str(move),
                    exact_stressed_uniform_quote_displacement_break_even=str(stressed_move),
                    minimum_tick_aligned_displacement_to_nonnegative=str(
                        (move / tick).to_integral_value(rounding=ROUND_CEILING) * tick
                    ),
                    minimum_stressed_tick_aligned_displacement_to_nonnegative=str(
                        (stressed_move / tick).to_integral_value(rounding=ROUND_CEILING) * tick
                    ),
                )
        window = snapshot.get("research_quote_window", {}).get("records", [])
        for w in window:
            for field in ("available_time", "as_of"):
                if w.get(field):
                    assert datetime.fromisoformat(w[field]) <= asof
        series = snapshot.get("research_bar_series", {})
        bar_counts = {str(k): len(v.get("research_bars", [])) for k, v in series.items()}
        result = run.get("result") or {}
        assessment = result.get("strategy_data_assessment") or {}
        traces = result.get("traces") or {}
        outputs = {k: v.get("output") for k, v in traces.items() if isinstance(v, dict) and v.get("output")}
        strategy = outputs.get("strategy") or {}
        row = dict(
            run_id=run["run_id"],
            instrument=run["instrument"],
            snapshot_at=snapshot["snapshot_at"],
            snapshot_sha256=run["snapshot_sha256"],
            rule_sha256=binding["rule_sha256"],
            bid=str(bid),
            ask=str(ask),
            tick_size=str(tick),
            multiplier=str(mult),
            fee_parameters=params["fees"],
            quote_samples=len(window),
            bar_counts=bar_counts,
            strategy_data_status=assessment.get("status"),
            workflow_decision=result.get("decision"),
            strategy_decision=strategy.get("decision"),
            scenarios=scenarios,
        )
        rows.append(row)
        if strategy:
            excerpts.append(
                dict(
                    run_id=run["run_id"],
                    instrument=run["instrument"],
                    snapshot_at=snapshot["snapshot_at"],
                    decision=strategy.get("decision"),
                    summary=strategy.get("summary"),
                    claims=strategy.get("claims"),
                    warnings=strategy.get("warnings"),
                )
            )
    aggregates = {}
    for instrument in sorted({r["instrument"] for r in rows}):
        subset = [r for r in rows if r["instrument"] == instrument]

        def bounds(field):
            vals = [D(r["scenarios"]["LONG"]["close_today"][field]) for r in subset]
            return dict(min=str(min(vals)), max=str(max(vals)))

        aggregates[instrument] = dict(
            snapshots=len(subset),
            quote_sample_counts=dict(Counter(r["quote_samples"] for r in subset)),
            bid_range=dict(min=str(min(D(r["bid"]) for r in subset)), max=str(max(D(r["bid"]) for r in subset))),
            fee_cny=bounds("round_trip_fees_cny"),
            flat_spread_fee_cny=bounds("spread_plus_fees_cny"),
            plus_one_adverse_tick_each_leg_cny=bounds("stressed_flat_price_loss_cny"),
            flat_linear_price_move=bounds("recorded_linear_price_move"),
            tick_aligned_displacement=bounds("minimum_tick_aligned_displacement_to_nonnegative"),
            stressed_tick_aligned_displacement=bounds("minimum_stressed_tick_aligned_displacement_to_nonnegative"),
        )
    # These two scenarios appear explicitly in the original Strategy text. The
    # target is an already observed price, NOT an exit known to occur afterwards.
    examples = []
    for run_id, direction, target, target_kind in (
        ("6ac7c87f-a888-5b38-b5a6-f18f3e72d656", "LONG", "9965", "prior_bid"),
        ("ffb1a2be-5ce1-53df-8442-8a9d8ec0c83a", "LONG", "664", "prior_bid"),
        ("ffb1a2be-5ce1-53df-8442-8a9d8ec0c83a", "SHORT", "663.5", "prior_ask"),
        ("105f9cff-6fbd-5dd8-947d-ec32967b36bb", "SHORT", "9955", "trade_low"),
        ("fb51cc6a-197c-5310-b178-f1729a1c31cf", "SHORT", "9840", "trade_low"),
        ("d6b607ab-a68f-544d-b672-e3cc7b1ccf94", "LONG", "663.5", "prior_bid"),
        ("d6b607ab-a68f-544d-b672-e3cc7b1ccf94", "SHORT", "661", "prior_ask"),
    ):
        run = next(r for r in frozen["runs"] if r["run_id"] == run_id)
        s = run["snapshot"]
        g = s["proposal_reference_inputs"]["governed_simulation"]
        p = g["rule_binding"]["parameters"]
        m, t = D(p["multiplier"]), D(p["tick_size"])
        q = s["quote_records"][0]
        entry = D(q["ask_price"] if direction == "LONG" else q["bid_price"])
        exit_ = D(target)
        prior = [
            w
            for w in s["research_quote_window"]["records"]
            if D(w["bid_price"] if direction == "LONG" else w["ask_price"]) == exit_
        ]
        if target_kind == "trade_low":
            prior = [
                b for v in s["research_bar_series"].values() for b in v.get("research_bars", []) if D(b["low"]) == exit_
            ]
        assert prior, (run_id, target)
        signed = D(1) if direction == "LONG" else D(-1)
        gross = signed * (exit_ - entry) * m
        fees = fee(p["fees"]["open"], entry, m) + fee(p["fees"]["close_today"], exit_, m)
        stressed_entry = entry + signed * t
        stressed_exit = exit_ - signed * t
        stressed_gross = signed * (stressed_exit - stressed_entry) * m
        stressed_fees = fee(p["fees"]["open"], stressed_entry, m) + fee(p["fees"]["close_today"], stressed_exit, m)
        examples.append(
            dict(
                run_id=run_id,
                direction=direction,
                entry=str(entry),
                hypothetical_exit=str(exit_),
                target_source_kind=target_kind,
                prior_target_observation_times=[w.get("as_of", w.get("end")) for w in prior],
                gross_cny=str(gross),
                fees_cny=str(fees),
                net_before_slippage_cny=str(gross - fees),
                net_one_adverse_tick_each_leg_cny=str(stressed_gross - stressed_fees),
                interpretation="Historical observed-price thought experiment recorded by Strategy; no target forecast, subsequent hit, signal, stop, fill or expectancy established.",
            )
        )
    assert len(frozen["runs"]) == 58
    return dict(
        status="OFFLINE_COST_ARITHMETIC_VERIFIED_ECONOMIC_EDGE_NOT_ESTABLISHED",
        metadata=dict(
            assigned_model="gpt-6.1-sol",
            assigned_reasoning_effort="medium",
            actual_model="NOT_EXPOSED",
            actual_reasoning_effort="NOT_EXPOSED",
            model_calls=0,
            production_writes=0,
        ),
        start=frozen["start"],
        cutoff=frozen["cutoff"],
        coverage=dict(
            runs=58, governed_snapshots=len(rows), missing=missing, recorded_arithmetic_equalities=comparison_count
        ),
        methodology=dict(
            unit="CNY / one lot; exact Decimal, unrounded",
            spread_fee="(ask-bid)*multiplier + entry_fee + opposite_quote_exit_fee",
            stress="One additional adverse tick each leg beyond quoted spread, fees recomputed at stressed prices.",
            movement="Recorded linear hurdle/multiplier holds fees fixed. Exact uniform quote displacement solves closing fee at moved exit; fixed spread assumed; tick-ceiling also reported.",
            temporal="Each snapshot only uses its own frozen quotes/window; availability checked not after snapshot_at. No later run informs an earlier choice.",
            limits=[
                "Current-quote discretionary binding has no locked deterministic entry/exit/stop/horizon policy; no reproducible counterfactual trade sequence is defined.",
                "Minute samples and OHLC bars do not identify intra-minute order of target/stop hits, executable depth, slippage or fills.",
                "Overlapping snapshots are not independent opportunities. Data sufficiency is analysis eligibility, not demonstrated positive expectancy.",
                "A correct cost hurdle and unsupported exit/stop rationale support abstention as a defensible judgment, but cannot prove all skipped opportunities unprofitable or that NO_TRADE was optimal.",
                "No formal net profit, win rate, missed-profit total, calibrated stop loss or trading edge is claimed.",
            ],
        ),
        strategy_output_coverage=dict(total=len(excerpts), decisions=dict(Counter(e["decision"] for e in excerpts))),
        aggregates=aggregates,
        recorded_hypothetical_examples=examples,
        per_run=rows,
        recorded_strategy_summaries=excerpts,
    )


if __name__ == "__main__":
    source = Path(sys.argv[1] if len(sys.argv) > 1 else ".runtime/candidate-replay-20261201/frozen.json")
    result = audit(json.loads(source.read_text()))
    result["input_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    Path(__file__).with_name("economics.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(
        json.dumps(
            {k: result[k] for k in ("status", "coverage", "aggregates", "recorded_hypothetical_examples")},
            ensure_ascii=False,
            indent=2,
        )
    )
