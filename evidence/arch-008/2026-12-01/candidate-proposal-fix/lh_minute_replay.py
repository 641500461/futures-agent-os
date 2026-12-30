"""Reproducible one-contract diagnostic using provider sixty-second trade bars."""

import argparse
import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from zoneinfo import ZoneInfo


HERE = Path(__file__).resolve().parent
PROTOCOL = HERE / "lh-minute-protocol.json"
LOCAL = ZoneInfo("Asia/Shanghai")
D = Decimal
MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Bar:
    start: datetime
    open: int
    high: int
    low: int
    close: int


def fees(entry, exit_price, cost):
    return cost["multiplier"] * (D(entry) * D(cost["open_rate"]) + D(exit_price) * D(cost["close_today_rate"]))


def load(source, spec):
    days = defaultdict(dict)
    tick = spec["cost"]["tick"]
    prior = None
    with source.open() as stream:
        for row in csv.DictReader(stream):
            assert row["symbol"].upper() == spec["contract"] and int(row["duration"]) == 60
            seconds, remainder = divmod(int(row["datetime"]), 1_000_000_000)
            assert remainder == seconds % 60 == 0
            stamp = datetime.fromtimestamp(seconds, UTC).astimezone(LOCAL)
            assert prior is None or stamp > prior
            prior = stamp
            raw = tuple(D(row[field]) for field in ("open", "high", "low", "close"))
            opening, high, low, closing = raw
            assert all(price > 0 and price % tick == 0 for price in raw)
            assert low <= min(opening, closing) <= max(opening, closing) <= high
            days[stamp.date()][stamp.strftime("%H:%M")] = Bar(stamp, *(int(price) for price in raw))
    complete = {}
    rejected = {}
    for day, bars in sorted(days.items()):
        phases = []
        for start, stop in spec["phase_intervals_shanghai"]:
            cur = datetime.fromisoformat(f"{day}T{start}").replace(tzinfo=LOCAL)
            end = datetime.fromisoformat(f"{day}T{stop}").replace(tzinfo=LOCAL)
            expected = []
            while cur < end:
                expected.append(cur.strftime("%H:%M"))
                cur += MINUTE
            phases.append(expected)
        expected = {stamp for phase in phases for stamp in phase}
        assert bars.keys() <= expected, (day, sorted(bars.keys() - expected))
        if bars.keys() == expected:
            complete[day.isoformat()] = [[bars[stamp] for stamp in phase] for phase in phases]
        else:
            rejected[day.isoformat()] = len(expected - bars.keys())
    return complete, rejected


def blocks(phase):
    for index in range(0, len(phase), 5):
        group = phase[index : index + 5]
        assert len(group) == 5 and group[-1].start - group[0].start == 4 * MINUTE
        yield Bar(
            group[0].start,
            group[0].open,
            max(row.high for row in group),
            min(row.low for row in group),
            group[-1].close,
        )


def side(family, bar, context):
    low = min(past.low for past in context)
    high = max(past.high for past in context)
    if family == "breakout" and low <= context[-1].close <= high:
        return (bar.close > high) - (bar.close < low)
    if family == "failed_breakout" and low <= bar.close <= high:
        if bar.low < low <= bar.close and bar.high <= high and bar.close > bar.open:
            return 1
        if bar.high > high >= bar.close and bar.low >= low and bar.close < bar.open:
            return -1
    return 0


def exit_trade(phase, entry_index, direction, stop, target, tick):
    last = min(entry_index + 19, len(phase) - 1)
    for index in range(entry_index, last + 1):
        bar = phase[index]
        if direction == 1:
            if bar.low <= stop:
                return index, min(bar.open, stop), "stop"
            if bar.high >= target + tick:
                return index, target, "target"
        else:
            if bar.high >= stop:
                return index, max(bar.open, stop), "stop"
            if bar.low <= target - tick:
                return index, target, "target"
    return last, phase[last].close, "time"


def replay(days, spec, family, extra, *, spread_ticks=1):
    cost = spec["cost"]
    tick = cost["tick"]
    penalty = (spread_ticks + extra) * tick
    window = spec["context_bars"]
    trades = []
    counts = Counter()
    for day, phases in days.items():
        for phase in phases:
            five = list(blocks(phase))
            free_at = 0
            for i in range(window, len(five)):
                decision = five[i]
                direction = side(family, decision, five[i - window : i])
                if not direction:
                    continue
                counts["signal_long" if direction == 1 else "signal_short"] += 1
                open_at = (i + 1) * 5
                if len(phase) - open_at < spec["minimum_remaining_minutes_at_entry"]:
                    counts["near_close"] += 1
                    continue
                if open_at < free_at:
                    counts["overlap"] += 1
                    continue
                assert phase[open_at].start == decision.start + 5 * MINUTE
                stop = decision.low - tick if direction == 1 else decision.high + tick
                risk_distance = direction * (decision.close - stop)
                target = decision.close + direction * 2 * risk_distance
                opening = phase[open_at].open
                entry = opening + direction * penalty
                stopped_exit = stop - direction * penalty
                risk = direction * (entry - stopped_exit) * cost["multiplier"] + fees(entry, stopped_exit, cost)
                if direction * (opening - stop) <= 0 or 2 * direction * (entry - decision.close) > risk_distance:
                    counts["entry_gap_or_cost"] += 1
                    continue
                if risk > cost["risk_cap_cny"]:
                    counts["one_lot_risk"] += 1
                    continue
                exit_at, base_price, reason = exit_trade(phase, open_at, direction, stop, target, tick)
                free_at = exit_at + 1
                price = base_price - direction * penalty
                net = direction * (price - entry) * cost["multiplier"] - fees(entry, price, cost)
                trades.append(
                    {
                        "day": day,
                        "entry_at": phase[open_at].start.isoformat(),
                        "exit_bar_start": phase[exit_at].start.isoformat(),
                        "side": "LONG" if direction == 1 else "SHORT",
                        "entry": entry,
                        "exit": price,
                        "stop": stop,
                        "target": target,
                        "reason": reason,
                        "net": net,
                        "modelled_initial_loss": risk,
                    }
                )
    signals = counts["signal_long"] + counts["signal_short"]
    assert 2 * signals == sum(counts.values()) + len(trades)
    return trades, counts


def money(number):
    return str(D(number).quantize(D("0.01")))


def measures(rows):
    gross_up = sum(row["net"] for row in rows if row["net"] > 0)
    gross_down = -sum(row["net"] for row in rows if row["net"] < 0)
    net = peak = drawdown = D(0)
    for row in rows:
        net += row["net"]
        peak = max(peak, net)
        drawdown = max(drawdown, peak - net)
    return {
        "trades": len(rows),
        "net_cny": money(net),
        "drawdown_cny": money(drawdown),
        "wins": sum(row["net"] > 0 for row in rows),
        "profit_factor": money(gross_up / gross_down) if gross_down else None,
        "by_exit": dict(Counter(row["reason"] for row in rows)),
    }


def main():
    args = argparse.ArgumentParser()
    args.add_argument("source", type=Path)
    args.add_argument("output", type=Path)
    paths = args.parse_args()
    spec = json.loads(PROTOCOL.read_text())
    days, excluded = load(paths.source, spec)
    dates = list(days)
    assert len(dates) >= 20
    split = len(dates) // 2
    periods = {"first": dates[:split], "later": dates[split:]}
    results = {}
    trades = {}
    for family, slip, (segment, subset) in product(spec["families"], range(3), periods.items()):
        rows, counts = replay({day: days[day] for day in subset}, spec, family, slip)
        key = f"{family}/{slip}/{segment}"
        results[key] = {
            "counts": counts,
            "all": measures(rows),
            **{d: measures([row for row in rows if row["side"] == d]) for d in ("LONG", "SHORT")},
        }
        trades[key] = rows
    eligible = []
    for family in spec["families"]:
        if all(
            results[f"{family}/1/{period}"]["all"]["trades"] >= 10
            and D(results[f"{family}/1/{period}"]["all"]["net_cny"]) > 0
            and D(results[f"{family}/2/{period}"]["all"]["net_cny"]) >= 0
            for period in periods
        ):
            eligible.append(family)
    result = {
        "source_sha256": sha256(paths.source.read_bytes()).hexdigest(),
        "protocol_sha256": sha256(PROTOCOL.read_bytes()).hexdigest(),
        "periods": periods,
        "incomplete_days_missing_minute_counts": excluded,
        "complete_days": len(days),
        "complete_minutes": sum(len(phase) for phases in days.values() for phase in phases),
        "runs": results,
        "meets_escalation_threshold": eligible,
        "trades": trades,
        "activation_allowed": False,
    }
    paths.output.write_text(json.dumps(result, indent=2, default=str) + "\n")


if __name__ == "__main__":
    main()
