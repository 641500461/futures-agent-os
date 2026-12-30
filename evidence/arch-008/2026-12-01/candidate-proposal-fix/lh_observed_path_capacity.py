"""Measure historical price-path room after decisions, with no hindsight strategy claim."""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from zoneinfo import ZoneInfo


LOCAL = ZoneInfo("Asia/Shanghai")
NS = 10**9
TICK = 5
MULTIPLIER = 16
FEE_RATE = Decimal("0.00020")
LOSS_CAP = 1000
EPOCH = datetime.fromtimestamp(0, timezone.utc)


def stamp(value):
    time = datetime.fromisoformat(value)
    assert time.utcoffset() is not None
    delta = time - EPOCH
    return (delta.days * 86400 + delta.seconds) * NS + delta.microseconds * 1000


def book_price(row, side):
    price = Decimal(row[f"{side}_price1"])
    quantity = Decimal(row[f"{side}_volume1"])
    if price.is_finite() and quantity.is_finite() and price > 0 and quantity >= 1 and price % TICK == 0:
        return int(price)
    return None


def load_ticks(path, dates):
    groups = defaultdict(list)
    current = 0
    with path.open() as stream:
        for row in csv.DictReader(stream):
            observed = int(row["datetime"])
            assert observed > current
            current = observed
            local = datetime.fromtimestamp(observed // NS, LOCAL)
            day = local.date().isoformat()
            if day in dates:
                groups[day].append((observed, book_price(row, "bid"), book_price(row, "ask")))
    assert set(groups) == dates
    return {day: ([q[0] for q in quotes], quotes) for day, quotes in groups.items()}


def net(entry, exit_price, side):
    return MULTIPLIER * (side * (exit_price - entry) - FEE_RATE * (entry + exit_price))


def path_capacity(raw, times, ready, start, end, side):
    """Best mark observed before stop or 10 minutes, then actual 10m/stop mark."""
    entry_window_start = max(ready + NS, start)
    if entry_window_start + 600 * NS >= end:
        return {"status": "insufficient_same_phase_horizon"}
    i = bisect_left(times, entry_window_start)
    entry = None
    while i < len(raw) and times[i] <= min(ready + 30 * NS, end - 600 * NS - 1):
        _, bid, ask = raw[i]
        if bid is not None and ask is not None and ask > bid:
            entry = (ask if side == 1 else bid) + side * TICK
            break
        i += 1
    if entry is None:
        return {"status": "no_eligible_entry_quote_in_window"}
    levels = [entry - side * TICK * step for step in range(1, LOSS_CAP // (TICK * MULTIPLIER) + 1)]
    stop = next(level for level in reversed(levels) if -net(entry, level - side * TICK, side) <= LOSS_CAP)
    start_ns = times[i]
    end_ns = start_ns + 600 * NS
    best = None
    for j in range(i + 1, len(raw)):
        event, bid, ask = raw[j]
        if event >= min(end, end_ns + 30 * NS):
            break
        executable = bid if side == 1 else ask
        if executable is None:
            continue
        exit_price = executable - side * TICK
        realized = net(entry, exit_price, side)
        if (executable - stop) * side <= 0:
            reason = "stop"
        elif event >= end_ns:
            reason = "ten_minute"
        else:
            reason = None
        if event <= end_ns and (best is None or realized > best[0]):
            best = (realized, event, exit_price)
        if reason:
            return {
                "status": "known_exit",
                "entry_ns": start_ns,
                "entry": entry,
                "stop": stop,
                "exit_ns": event,
                "exit": exit_price,
                "exit_reason": reason,
                "exit_net_cny": realized,
                "best_earlier_net_cny": None if best is None else best[0],
                "best_earlier_ns": None if best is None else best[1],
            }
    return {
        "status": "unresolved_exit",
        "entry_ns": start_ns,
        "entry": entry,
        "stop": stop,
        "best_earlier_net_cny": None if best is None else best[0],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("frozen", "replay", "ticks", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    all_runs = json.loads(args.frozen.read_text())["runs"]
    cohorts = {item["run_id"]: item for item in json.loads(args.replay.read_text())["rows"]}
    sample = [
        item
        for item in all_runs
        if item["instrument"] == "DCE.LH2701"
        and cohorts[item["run_id"]]["stage"] in {"data_pass_defer", "data_pass_no_trade"}
    ]
    assert len(sample) == 17
    tick_days = load_ticks(args.ticks, {item["created_at"][:10] for item in sample})
    rows = []
    for item in sample:
        snapshot = item["snapshot"]
        start = stamp(snapshot["phase_start"])
        end = stamp(snapshot["phase_end"])
        ready = stamp(item["updated_at"])
        times, quotes = tick_days[item["created_at"][:10]]
        row = {"run_id": item["run_id"], "created_at": item["created_at"], "finished_at": item["updated_at"]}
        row.update(
            {name: path_capacity(quotes, times, ready, start, end, side) for name, side in (("LONG", 1), ("SHORT", -1))}
        )
        rows.append(row)
    summary = {}
    for side in ("LONG", "SHORT"):
        states = Counter(row[side]["status"] for row in rows)
        summary[side] = {
            "path_states": states,
            "any_positive_exit_mark_before_stop_or_ten_minutes": sum(
                (row[side].get("best_earlier_net_cny") or 0) > 0 for row in rows
            ),
            "fixed_stop_or_timed_exit_positive": sum((row[side].get("exit_net_cny") or 0) > 0 for row in rows),
        }
    output = {
        "status": "HINDSIGHT_PATH_DIAGNOSTIC_ONLY",
        "eligible_for_promotion": False,
        "inputs_sha256": {
            name: sha256(getattr(args, name).read_bytes()).hexdigest() for name in ("frozen", "replay", "ticks")
        },
        "phase_local": True,
        "qualified_archived_runs": len(sample),
        "summary": summary,
        "paths": rows,
        "boundary": "Counterfactual one-lot executable side price after archived workflow finished plus one second; no choice of side in advance is inferred.",
        "costs": "Real L1 spread, one adverse tick per leg, current 0.00020 per-side fee, initial modeled stop loss capped at 1000 CNY.",
        "limits": [
            "Best observed mark uses the future and is not a realizable strategy estimate.",
            "Separate long and short paths overlap across runs; no account or trades constructed.",
            "Event time and historical displayed depth are research assumptions; no actual queue/availability proof.",
        ],
    }
    args.output.write_text(json.dumps(output, indent=2, ensure_ascii=False, default=str) + "\n")


if __name__ == "__main__":
    main()
