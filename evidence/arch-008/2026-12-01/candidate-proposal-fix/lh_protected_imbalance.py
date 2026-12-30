"""Test a new bounded-exit variant against held-back chronological days."""

import argparse
from bisect import bisect_left
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from lh_frozen_tick_replay import observations, opportunities, measures, stamp, SECOND, TICK
from lh_minute_replay import load, PROTOCOL


PROTECTED_PROTOCOL = Path(__file__).with_name("lh-protected-imbalance-protocol.json")


def simulate(quotes, times, signals, invert, adverse_ticks):
    trade_log = []
    excluded = Counter()
    free_after = -1
    slip = adverse_ticks * TICK
    for decision, end, original_side, _, streak in signals:
        if streak != 2:
            continue
        if end - decision <= 11 * 60 * SECOND:
            excluded["session_end"] += 1
            continue
        if decision <= free_after:
            excluded["one_position_limit"] += 1
            continue
        index = bisect_left(times, decision + SECOND)
        if index == len(times) or times[index] > decision + 30 * SECOND:
            excluded["no_fresh_executable_quote"] += 1
            continue
        event, bid, ask, _, _ = quotes[index]
        if ask - bid != TICK:
            excluded["initial_spread"] += 1
            continue
        side = -original_side if invert else original_side
        entry = (ask if side == 1 else bid) + side * slip
        stop = entry - side * 4 * TICK
        target = entry + side * 8 * TICK
        worst_exit = stop - side * TICK
        fees = Decimal(".00020") * (entry + worst_exit) * 16
        if 16 * side * (entry - worst_exit) + fees > 1000:
            excluded["one_lot_risk"] += 1
            continue
        trip = {
            "signal_ns": decision,
            "side": "LONG" if side == 1 else "SHORT",
            "open_ns": event,
            "entry": entry,
            "stop": stop,
            "target": target,
            "exit_ns": None,
            "exit": None,
            "reason": None,
        }
        time_exit = event + 10 * 60 * SECOND
        for i in range(index + 1, len(quotes)):
            now, next_bid, next_ask, _, _ = quotes[i]
            if now >= end:
                break
            price = next_bid if side == 1 else next_ask
            if (price - stop) * side <= 0:
                reason = "STOP"
            elif (price - target) * side >= 0:
                reason = "TARGET"
            elif now >= time_exit:
                reason = "TIME"
            else:
                continue
            trip.update(exit_ns=now, exit=price - side * slip, reason=reason)
            break
        trade_log.append(trip)
        if trip["exit_ns"] is None:
            excluded["unresolved_position"] += 1
            break
        free_after = trip["exit_ns"]
    return trade_log, excluded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ticks", "minutes", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    source = json.loads(PROTOCOL.read_text())
    days, _ = load(args.minutes, source)
    phases = {
        day: [(stamp(p[0].start), stamp(p[-1].start + timedelta(minutes=1))) for p in group]
        for day, group in days.items()
        if "2026-11-12" <= day <= "2026-12-01"
    }
    assert len(phases) == 14
    quotes, coverage, gaps = observations(args.ticks, [p for group in phases.values() for p in group])
    times = [row[0] for row in quotes]
    dates = list(phases)
    periods = {"first": dates[:7], "later": dates[7:]}
    results = {}
    for split, sample_days in periods.items():
        signals, counts = opportunities(quotes, times, [p for day in sample_days for p in phases[day]])
        for arm in ("follow", "fade"):
            for adverse in (0, 1):
                rows, skipped = simulate(quotes, times, signals, arm == "fade", adverse)
                exits = Counter(row["reason"] for row in rows if row["reason"])
                results[f"{split}/{arm}/{adverse}"] = {
                    "minutes": counts,
                    "skipped": skipped,
                    "closed": sum(exits.values()),
                    "exit_counts": exits,
                    "all": measures(rows, 1),
                    "by_side": {
                        direction: measures([row for row in rows if row["side"] == direction], 1)
                        for direction in ("LONG", "SHORT")
                    },
                    "trades": rows,
                }
    possible_forward_study = [
        arm
        for arm in ("follow", "fade")
        if all(
            results[f"{period}/{arm}/1"]["closed"] >= 10
            and not results[f"{period}/{arm}/1"]["skipped"].get("unresolved_position")
            and Decimal(results[f"{period}/{arm}/1"]["all"]["realized_cny"]) > 0
            for period in periods
        )
    ]
    args.output.write_text(
        json.dumps(
            {
                "status": "RESEARCH_ONLY",
                "activation_allowed": False,
                "protocol_sha256": sha256(PROTECTED_PROTOCOL.read_bytes()).hexdigest(),
                "tick_sha256": sha256(args.ticks.read_bytes()).hexdigest(),
                "dates": periods,
                "availability_assumption": "provider event time and fixed one second latency",
                "phases": coverage,
                "invalid": gaps,
                "possible_forward_study": possible_forward_study,
                "results": results,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
