"""Price-path diagnostic for the existing frozen LH imbalance hypothesis."""

import argparse
from bisect import bisect_right
from collections import Counter
import csv
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
import json

from futures_agent_os.learning_review.arch_learning import digest

from lh_minute_replay import load, PROTOCOL

D = Decimal
SECOND = 1_000_000_000
TICK = 5


def stamp(value):
    return int(value.timestamp()) * SECOND


def observations(source, phases):
    starts = [start for start, _ in phases]
    quotes = []
    by_phase = Counter()
    gaps = Counter()
    invalid = Counter()
    prior_in_phase = {}
    prior_time = 0
    prior_id = None
    with source.open() as stream:
        for row in csv.DictReader(stream):
            event = int(row["datetime"])
            seq = int(row["id"])
            assert event > prior_time and (prior_id is None or seq > prior_id)
            prior_time = event
            phase = bisect_right(starts, event) - 1
            if phase < 0 or not phases[phase][0] <= event < phases[phase][1]:
                prior_id = seq
                continue
            prior_event = prior_in_phase.get(phase, phases[phase][0])
            gaps[phase] = max(gaps[phase], event - prior_event)
            prior_in_phase[phase] = event
            if prior_id is not None and seq != prior_id + 1 and by_phase[phase] > 0:
                invalid["provider_sequence_gap_inside_session"] += seq - prior_id - 1
            prior_id = seq
            try:
                raw = [D(row[key]) for key in ("bid_price1", "ask_price1", "bid_volume1", "ask_volume1")]
                bid, ask, bqty, aqty = map(int, raw)
            except ValueError, InvalidOperation, OverflowError:
                invalid["non_decimal_or_unavailable"] += 1
                continue
            if raw != [bid, ask, bqty, aqty] or not (0 < bid < ask and bqty > 0 and aqty > 0):
                invalid["invalid_two_sided"] += 1
                continue
            if bid % TICK or ask % TICK:
                invalid["off_grid"] += 1
                continue
            by_phase[phase] += 1
            quotes.append((event, bid, ask, bqty, aqty))
    phase_stats = []
    for i, (start, end) in enumerate(phases):
        gap = max(gaps[i], end - prior_in_phase.get(i, start))
        phase_stats.append(
            {
                "start_utc": datetime.fromtimestamp(start // SECOND, UTC).isoformat(),
                "valid_quotes": by_phase[i],
                "maximum_event_gap_seconds": gap / SECOND,
            }
        )
    return quotes, phase_stats, invalid


def opportunities(quotes, time, phases):
    signals = []
    coverage = Counter()
    for start, end in phases:
        side, streak = 0, 0
        for decision in range(start, end, 60 * SECOND):
            coverage["minute_boundaries"] += 1
            previous = bisect_right(time, decision) - 1
            current = 0
            if previous >= 0 and max(start, decision - 30 * SECOND) <= time[previous]:
                coverage["eligible_boundaries"] += 1
                _, bid, ask, bqty, aqty = quotes[previous]
                if 5 * abs(bqty - aqty) >= bqty + aqty:
                    current = 1 if bqty > aqty else -1
            streak = streak + 1 if current and current == side else int(bool(current))
            side = current
            if current:
                anchor = ask if current == 1 else bid
                stop = anchor - current * 2 * TICK
                signals.append((decision, end, current, stop, streak))
    return signals, coverage


def replay(quotes, times, signals, persistence):
    counts = Counter()
    trips = []
    free_at = 0
    carried = None
    for decision, end, side, stop, streak in signals:
        if persistence and streak != 2:
            continue
        counts["signals_long" if side == 1 else "signals_short"] += 1
        if decision <= free_at:
            counts["position_open"] += 1
            continue
        index = bisect_right(times, decision)
        horizon = min(end - 1, decision + 30 * SECOND)
        if index == len(times) or times[index] > horizon:
            counts["no_next_eligible_quote"] += 1
            continue
        effective, bid, ask, _, _ = quotes[index]
        entry = ask if side == 1 else bid
        if (entry - stop) * side <= 0:
            counts["entry_past_structural_stop"] += 1
            continue
        trip = {
            "signal_ns": decision,
            "side": "LONG" if side == 1 else "SHORT",
            "open_ns": effective,
            "entry": entry,
            "stop": stop,
            "exit_ns": None,
            "exit": None,
        }
        counts["accepted_entries"] += 1
        for quote_index in range(index + 1, len(quotes)):
            event, bid, ask, _, _ = quotes[quote_index]
            executable = bid if side == 1 else ask
            if (executable - stop) * side <= 0:
                trip.update(exit_ns=event, exit=executable)
                free_at = event
                break
        if trip["exit_ns"] is None:
            carried = trip
            free_at = times[-1]
        trips.append(trip)
    return trips, counts, carried


def measures(trades, fee_multiple):
    net = peak = drawdown = D(0)
    won = 0
    rate = D(".00020") * fee_multiple
    for trip in trades:
        price = trip["exit"]
        if price is None:
            continue
        entry = trip["entry"]
        side = 1 if trip["side"] == "LONG" else -1
        delta = 16 * (side * (price - entry) - rate * (price + entry))
        won += delta > 0
        net += delta
        peak = max(peak, net)
        drawdown = max(drawdown, peak - net)
    return {"realized_cny": str(net), "max_realized_trade_drawdown_cny": str(drawdown), "wins": won}


def main():
    parser = argparse.ArgumentParser()
    for name in ("ticks", "minute_bars", "frozen", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    frozen = json.loads(args.frozen.read_text())["freeze"]
    assert digest({k: v for k, v in frozen.items() if k != "freeze_sha256"}) == frozen["freeze_sha256"]
    assert frozen["hypothesis"]["owner_rule_parameters"]["stop_ticks"] == 2
    assert frozen["hypothesis"]["owner_rule_parameters"]["take_profit"] is None
    assert frozen["hypothesis"]["owner_rule_parameters"]["time_exit"] is None
    owner_name = "src/futures_agent_os/accounting_settlement/persistent_simulation.py"
    assert (
        sha256(Path(owner_name).read_bytes()).hexdigest()
        == frozen["source_manifest"]["owner_and_research_code"][owner_name]
    )
    spec = json.loads(PROTOCOL.read_text())
    days, _ = load(args.minute_bars, spec)
    phases = [
        (stamp(phase[0].start), stamp(phase[-1].start + timedelta(minutes=1)))
        for day, groups in days.items()
        if "2026-11-12" <= day <= "2026-12-01"
        for phase in groups
    ]
    quotes, phase_stats, invalid = observations(args.ticks, phases)
    assert quotes and min(item["valid_quotes"] for item in phase_stats) > 0
    times = [row[0] for row in quotes]
    signals, coverage = opportunities(quotes, times, phases)
    arms = {}
    for name, persistence in (("one_observation", False), ("two_consecutive", True)):
        trips, counts, carried = replay(quotes, times, signals, persistence)
        arms[name] = {
            "counts": counts,
            "unclosed": carried,
            "performance": {str(mult): measures(trips, mult) for mult in (1, 2)},
            "trades": trips,
        }
    base = arms["one_observation"]
    compare = arms["two_consecutive"]
    denom = base["counts"]["accepted_entries"]
    stress = D(compare["performance"]["2"]["realized_cny"]) - D(base["performance"]["2"]["realized_cny"])
    output = {
        "kind": "INCOMPLETE_LH_ONLY_PATH_DIAGNOSTIC",
        "activation_allowed": False,
        "minimum_days_frozen": 20,
        "days_observed": len(phases) // 3,
        "source_rows_used": len(quotes),
        "inputs": {
            key: sha256(getattr(args, key).read_bytes()).hexdigest() for key in ("ticks", "minute_bars", "frozen")
        },
        "coverage": coverage,
        "invalid": invalid,
        "phases": phase_stats,
        "arms": arms,
        "stress_realized_difference_cny_per_control_entry": str(stress / denom) if denom else None,
        "limits": [
            "Provider replay event times stand in for actual local availability; the feed is not original retention.",
            "Executable side quotes simulate displayed one-lot liquidity; no actual orders or fills.",
            "Realized trade-equity drawdown excludes mark-to-market; no claim to meet frozen drawdown gate.",
            "Research mechanics only; current owner limits, runtime latency and instrument release outside this replay.",
            "Fewer than 20 complete trading dates and missing I arm; no completion of registered hypothesis.",
        ],
    }
    args.output.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
