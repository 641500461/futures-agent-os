"""Measure post-decision quote room at fixed horizons; no signal or simulated fills."""

from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import json

from economics import fee

HERE = Path(__file__).resolve().parent
INPUT = Path(".runtime/candidate-replay-20261201/frozen.json")
HORIZONS = (5, 10, 15)
MAX_WAIT = timedelta(seconds=90)
INSTRUMENT = "DCE.LH2701"


def parsed(value):
    return datetime.fromisoformat(value)


def phase(snapshot):
    return snapshot["phase_start"], snapshot["phase_end"]


def observations(runs):
    # Later frozen runs preserve earlier RAM samples. Index by when each
    # quote actually became available, not when a later run saved it.
    market = defaultdict(dict)
    for run in runs:
        snap = run["snapshot"]
        cutoff = parsed(snap["snapshot_at"])
        for row in snap["research_quote_window"]["records"] + snap["quote_records"]:
            event, available, as_of = (parsed(row[k]) for k in ("event_time", "available_time", "as_of"))
            bid, ask = (Decimal(row[k]) for k in ("bid_price", "ask_price"))
            sizes = tuple(Decimal(row[k]) for k in ("bid_size", "ask_size"))
            assert event <= as_of <= cutoff and available <= as_of
            if bid > 0 and ask >= bid and min(sizes) >= 1:
                market[phase(snap)][(as_of, event, row["observation_sha256"])] = (bid, ask)
    return {key: sorted(rows.items()) for key, rows in market.items()}


def quote_after(times, rows, target):
    for index in range(bisect_left(times, target), len(times)):
        as_of, event, _ = rows[index][0]
        if as_of > target + MAX_WAIT:
            return None
        if event >= target:
            return rows[index]
    return None


def round_trip(params, entry, exit_, direction, stress_ticks):
    tick, multiplier = (Decimal(params[key]) for key in ("tick_size", "multiplier"))
    stress = tick * stress_ticks
    entry_price = entry[1][1] + stress if direction == "long" else entry[1][0] - stress
    exit_price = exit_[1][0] - stress if direction == "long" else exit_[1][1] + stress
    delta = (exit_price - entry_price) if direction == "long" else (entry_price - exit_price)
    fees = fee(params["fees"]["open"], entry_price, multiplier) + fee(
        params["fees"]["close_today"], exit_price, multiplier
    )
    return dict(entry=str(entry_price), exit=str(exit_price), net=str(delta * multiplier - fees))


def run_check(frozen, replay):
    runs = [r for r in frozen["runs"] if r["instrument"] == INSTRUMENT]
    stages = {r["run_id"]: r["stage"] for r in replay["rows"]}
    book = observations(runs)
    out = []
    for row in runs:
        snap = row["snapshot"]
        end = parsed(row["updated_at"])
        records = book[phase(snap)]
        times = [record[0][0] for record in records]
        params = snap["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]
        entry = quote_after(times, records, end)
        source_stage = stages[row["run_id"]]
        entry_state = {
            "run_id": row["run_id"],
            "decision_at": end.isoformat(),
            "stage": source_stage,
            "verdict": row["result"]["decision"],
            "paths": {},
        }
        if entry:
            entry_state["entry_quote_at"] = entry[0][0].isoformat()
            for horizon in HORIZONS:
                target = entry[0][0] + timedelta(minutes=horizon)
                exit_ = quote_after(times, records, target)
                if exit_:
                    entry_state["paths"][str(horizon)] = {
                        "exit_quote_at": exit_[0][0].isoformat(),
                        "long": round_trip(params, entry, exit_, "long", 0),
                        "short": round_trip(params, entry, exit_, "short", 0),
                        "long_stress": round_trip(params, entry, exit_, "long", 1),
                        "short_stress": round_trip(params, entry, exit_, "short", 1),
                    }
        out.append(entry_state)
    summary = {}
    for label, subset in [
        ("all", out),
        (
            "data_sufficient_no_trade_or_defer",
            [row for row in out if row["stage"] in {"data_pass_no_trade", "data_pass_defer"}],
        ),
    ]:
        summary[label] = {"run_count": len(subset), "by_horizon": {}}
        for h in HORIZONS:
            paths = [r["paths"][str(h)] for r in subset if str(h) in r["paths"]]
            summary[label]["by_horizon"][str(h)] = dict(
                observed=len(paths),
                positive={
                    direction: sum(Decimal(p[direction]["net"]) > 0 for p in paths)
                    for direction in ("long", "short", "long_stress", "short_stress")
                },
            )
    return {
        "instrument": INSTRUMENT,
        "cohort": [frozen["start"], frozen["cutoff"]],
        "method": {
            "entry": "first preserved two-sided quote with event timestamp at or after workflow completion",
            "exit": "first preserved quote event at or after entry as_of plus fixed interval",
            "max_wait_seconds": 90,
            "horizons_minutes": list(HORIZONS),
            "same_continuous_phase": True,
            "cost": "governed open and same-day close fees, cross bid/ask; stress is 1 extra adverse tick per leg",
            "interpretation": "Ex-post signed price room for both directions on each input, not a signal, order or strategy expectancy. No stop/target, no intra-minute path. Overlapping windows are not independent; missing legs are excluded.",
        },
        "summary": summary,
        "rows": out,
    }


if __name__ == "__main__":
    data = run_check(json.loads(INPUT.read_text()), json.loads((HERE / "replay.json").read_text()))
    (HERE / "pork-path-check.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(data["summary"], ensure_ascii=False, indent=2))
