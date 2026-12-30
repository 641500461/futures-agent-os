"""Fixed opening-to-closing momentum diagnostic. No network or production writes."""

from __future__ import annotations
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import csv
import hashlib
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "candidate-proposal-fix"))
from lh_minute_replay import load as load_minutes, PROTOCOL as MINUTE_SOURCE_PROTOCOL  # noqa: E402 - sibling evidence directory added above

ROOT = Path(".runtime/pork-imbalance-20261201")
TZ = ZoneInfo("Asia/Shanghai")
NS = 10**9
SPEC = json.loads((HERE / "protocol.json").read_text())
C = SPEC["cost"]
T = D(C["tick"])
M = D(C["multiplier"])
CAP = D(C["risk_cap_cny"])


def timestamp(day, clock):
    return datetime.fromisoformat(day + "T" + clock).replace(tzinfo=TZ)


def ns(value):
    return int(value.timestamp()) * NS


def fee(entry, exit_):
    return M * (entry * D(C["open_rate"]) + exit_ * D(C["close_today_rate"]))


def net(entry, exit_, side):
    return M * side * (exit_ - entry) - fee(entry, exit_)


def risk_stop(entry, side, exit_penalty):
    """Largest tick-valid initial stop distance satisfying fixed research cap."""
    assert entry > 0 and entry % T == 0 and side in (-1, 1)
    best = None
    for steps in range(1, int(CAP / (M * T)) + 1):
        stop = entry - side * T * steps
        exit_ = stop - side * exit_penalty
        if exit_ <= 0:
            continue
        loss = -net(entry, exit_, side)
        if loss <= CAP:
            best = (stop, loss, steps)
    return best


def direction(bars, benchmark="momentum"):
    if benchmark == "always_long":
        return 1
    if benchmark == "always_short":
        return -1
    delta = bars["09:29"].close - bars["09:00"].open
    return (delta > 0) - (delta < 0)


def minute_trade(day, bars, entry_clock, benchmark):
    side = direction(bars, benchmark)
    base = dict(day=day, side=side, decision_at=timestamp(day, "14:30").isoformat())
    if not side:
        return dict(base, status="ZERO_SIGNAL")
    start, end = timestamp(day, entry_clock), timestamp(day, "14:59")
    penalty = T * (C["minute_crossing_ticks_each_leg"] + C["adverse_ticks_each_leg"])
    entry = D(bars[entry_clock].open) + side * penalty
    protection = risk_stop(entry, side, penalty)
    if protection is None:
        return dict(base, status="RISK_UNAFFORDABLE")
    stop, risk, width = protection
    now = start
    while now < end:
        b = bars[now.strftime("%H:%M")]
        if D(b.low) <= stop if side == 1 else D(b.high) >= stop:
            mark = min(D(b.open), stop) if side == 1 else max(D(b.open), stop)
            reason = "STOP"
            break
        now += timedelta(minutes=1)
    else:
        opening = D(bars["14:59"].open)
        hit = side * (opening - stop) <= 0
        mark = opening
        reason = "STOP_GAP_AT_TIME" if hit else "TIME"
    exit_ = mark - side * penalty
    return dict(
        base,
        status="CLOSED",
        entry_at=start.isoformat(),
        entry=entry,
        stop=stop,
        stop_width_ticks=width,
        modelled_initial_loss=risk,
        exit_at=now.isoformat(),
        exit=exit_,
        reason=reason,
        net=net(entry, exit_, side),
    )


def maybe_price(row, key, size):
    try:
        p, q = D(row[key]), D(row[size])
    except Exception:
        return None
    return p if p.is_finite() and q.is_finite() and p > 0 and p % T == 0 and q >= 1 else None


def ticks(source):
    byday = defaultdict(list)
    prior = 0
    priorid = None
    gaps = 0
    raw = 0
    for r in csv.DictReader(source.open()):
        event, seq = int(r["datetime"]), int(r["id"])
        assert event > prior and (priorid is None or seq > priorid)
        if priorid is not None:
            gaps += seq - priorid - 1
        prior, priorid = event, seq
        raw += 1
        day = datetime.fromtimestamp(event // NS, timezone.utc).astimezone(TZ).date().isoformat()
        byday[day].append(
            (event, maybe_price(r, "bid_price1", "bid_volume1"), maybe_price(r, "ask_price1", "ask_volume1"), seq)
        )
    return byday, dict(raw_rows=raw, sequence_gap_count=gaps)


def tick_trade(day, bars, quotes, entry_clock, benchmark):
    side = direction(bars, benchmark)
    base = dict(day=day, side=side, decision_at=timestamp(day, "14:30").isoformat())
    if not side:
        return dict(base, status="ZERO_SIGNAL")
    start, time_exit, end = map(lambda t: ns(timestamp(day, t)), (entry_clock, "14:59", "15:00"))
    times = [q[0] for q in quotes]
    i = bisect_left(times, start + NS)
    entry_index = None
    unavailable_entry = 0
    while i < len(quotes) and quotes[i][0] <= start + 30 * NS:
        event, bid, ask, seq = quotes[i]
        if bid is not None and ask is not None and bid < ask:
            entry_index = i
            break
        unavailable_entry += 1
        i += 1
    if entry_index is None:
        return dict(base, status="ENTRY_UNAVAILABLE", unavailable_entry_quotes=unavailable_entry)
    event, bid, ask, seq = quotes[entry_index]
    penalty = T * C["adverse_ticks_each_leg"]
    entry = (ask if side == 1 else bid) + side * penalty
    protection = risk_stop(entry, side, penalty)
    if protection is None:
        return dict(base, status="RISK_UNAFFORDABLE")
    stop, risk, width = protection
    details = dict(
        base,
        entry_ns=event,
        entry_id=seq,
        entry=entry,
        stop=stop,
        stop_width_ticks=width,
        modelled_initial_loss=risk,
        unavailable_entry_quotes=unavailable_entry,
        unavailable_exit_quotes=0,
        first_unavailable_exit_ns=None,
    )
    for event, bid, ask, seq in quotes[entry_index + 1 :]:
        if event >= end:
            break
        executable = bid if side == 1 else ask
        if executable is None:
            details["unavailable_exit_quotes"] += 1
            if details["first_unavailable_exit_ns"] is None:
                details["first_unavailable_exit_ns"] = event
            continue
        if side * (executable - stop) <= 0:
            reason = "STOP"
        elif event >= time_exit:
            reason = "TIME"
        else:
            continue
        exit_ = executable - side * penalty
        return dict(
            details,
            status="CLOSED",
            exit_ns=event,
            exit_id=seq,
            exit_side_observed=executable,
            exit=exit_,
            reason=reason,
            net=net(entry, exit_, side),
        )
    return dict(details, status="UNRESOLVED", exit=None, net=None, reason="NO_PRICED_LIQUIDATION_BY_PHASE_END")


def measures(rows):
    closed = [r for r in rows if r["status"] == "CLOSED"]
    total = peak = draw = D(0)
    for r in closed:
        total += r["net"]
        peak = max(peak, total)
        draw = max(draw, peak - total)
    return dict(
        status_counts=dict(Counter(r["status"] for r in rows)),
        closed=len(closed),
        net_cny=total,
        realized_trade_drawdown_cny=draw,
        wins=sum(r["net"] > 0 for r in closed),
        exits=dict(Counter(r["reason"] for r in closed)),
        unavailable_entry_quotes=sum(r.get("unavailable_entry_quotes", 0) for r in rows),
        unavailable_exit_quotes=sum(r.get("unavailable_exit_quotes", 0) for r in rows),
    )


def audit():
    minute_path = ROOT / "lh2701-serial-1m.csv"
    tick_path = ROOT / "lh2701-backtest-ticks.csv"
    days, rejected = load_minutes(minute_path, json.loads(MINUTE_SOURCE_PROTOCOL.read_text()))
    assert len(days) == 44
    bars = {day: {b.start.strftime("%H:%M"): b for phase in phases for b in phase} for day, phases in days.items()}
    raw, coverage = ticks(tick_path)
    tickdays = [d for d in bars if "2026-11-12" <= d <= "2026-12-01"]
    assert len(tickdays) == 14 and all(d in raw for d in tickdays)
    dates = list(bars)
    periods = {
        "minute": {"first": dates[:22], "later": dates[22:]},
        "tick": {"first": tickdays[:7], "later": tickdays[7:]},
    }
    arms = {}
    for model, segments in periods.items():
        for period, chosen in segments.items():
            for clock in SPEC["entry_times_shanghai"]:
                for benchmark in SPEC["benchmarks"]:
                    rows = []
                    halted = False
                    for day in chosen:
                        if halted:
                            rows.append(dict(day=day, status="HALTED_AFTER_UNRESOLVED"))
                            continue
                        row = (
                            minute_trade(day, bars[day], clock, benchmark)
                            if model == "minute"
                            else tick_trade(day, bars[day], raw[day], clock, benchmark)
                        )
                        rows.append(row)
                        halted = row["status"] == "UNRESOLVED"
                    arms[f"{model}/{period}/{clock}/{benchmark}"] = dict(summary=measures(rows), rows=rows)
    eligible = all(
        arms[f"{model}/{period}/{clock}/momentum"]["summary"]["net_cny"] > 0
        and not any(
            arms[f"{model}/{period}/{clock}/momentum"]["summary"]["status_counts"].get(k, 0)
            for k in ("UNRESOLVED", "ENTRY_UNAVAILABLE", "HALTED_AFTER_UNRESOLVED")
        )
        and (model != "tick" or arms[f"{model}/{period}/{clock}/momentum"]["summary"]["closed"] >= 5)
        for model in periods
        for period in ("first", "later")
        for clock in SPEC["entry_times_shanghai"]
    )
    return dict(
        protocol_sha256=hashlib.sha256((HERE / "protocol.json").read_bytes()).hexdigest(),
        source_sha256={str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (minute_path, tick_path)},
        implementation_model="NOT_EXPOSED",
        implementation_reasoning_effort="NOT_EXPOSED",
        requested_route="GPT-6.1 Sol/medium",
        activation_allowed=False,
        qualifies_only_for_new_forward_study=eligible,
        periods=periods,
        minute_grid_exclusions=rejected,
        tick_coverage=coverage,
        arms=arms,
        limits=[
            "Previously inspected dates; chronology is not blinded out-of-sample proof. Paper does not test LH.",
            "Finalized minute bars assume availability; L1 event time assumes availability with fixed1second entry delay.",
            "No full exchange-calendar completeness claim or historical rule/risk reconstruction.",
            "Stop risk1000 is initial estimate; gaps or missing liquidation sides can exceed cap.",
            "Per-side L1 exits deliberately allow valid one-sided liquidation quotes; depth is displayed only, no queue/order/fill proof.",
            "Unresolved positions halt each half account; closed-only PnL excludes mark-to-market.",
        ],
    )


if __name__ == "__main__":
    output = audit()
    (HERE / "result.json").write_text(json.dumps(output, indent=2, default=str) + "\n")
    for key, value in output["arms"].items():
        print(key, json.dumps(value["summary"], default=str))
    print("qualifies_only_for_new_forward_study", output["qualifies_only_for_new_forward_study"])
