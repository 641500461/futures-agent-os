"""Bar-level counterfactual. No order, provider, account, raw storage or quote path."""

from collections import Counter
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from futures_agent_os.agent_orchestration.bar_candidate import ARMS, MINUTES, propose

LOCAL = ZoneInfo("Asia/Shanghai")
LATENCIES = (180, 60, 240)


def sessions(instrument, day, previous):
    def span(label, d, h, m, length):
        return label, datetime.combine(d, time(h, m), LOCAL), length

    spans = []
    if instrument != "DCE.LH2701" and (day - previous).days == (3 if previous.weekday() == 4 else 1):
        spans.append(span("NIGHT", previous, 21, 0, 120))
    return spans + [span("AM1", day, 9, 0, 75), span("AM2", day, 10, 30, 60), span("PM", day, 13, 30, 90)]


def touch(price, stop, target, side):
    if side * (price - stop) <= 0:
        return "STOP"
    if side * (price - target) >= 0:
        return "TARGET"
    return None


def hits(bar, stop, target, side):
    return (bar.low <= stop, bar.high >= target) if side == 1 else (bar.high >= stop, bar.low <= target)


def close(path, costs, minute, entry, stop, target, side):
    gap = False
    for i in range(minute, 16):
        bar = path[i]
        if bar is None or bar.volume <= 0:
            gap = True
            continue
        kind = touch(bar.open, stop, target, side)
        ambiguous = intrabar = False
        if kind:
            price = bar.open if kind == "STOP" else target
        elif i == 15:
            # At the time limit only the opening is observable.
            kind, price = "TIME", bar.open
        else:
            invalid, met = hits(bar, stop, target, side)
            if not invalid and not met:
                continue
            ambiguous = invalid and met
            intrabar = True
            kind, price = ("STOP", stop) if invalid else ("TARGET", target)
        return dict(
            status="CLOSED",
            exit=kind,
            gap=gap,
            ambiguous=ambiguous,
            intrabar=intrabar,
            exit_minute=i,
            net={str(k): str(costs.net(side, entry, price, k)) for k in (0, 1, 2)},
        )
    return dict(status="UNRESOLVED")


def trial(signal, costs, path, delay):
    """path[0] begins after the last input candle. No same-close fills."""
    minute = delay // 60
    side = 1 if signal["direction"] == "LONG" else -1
    stop, target, lo, hi = [Decimal(signal[k]) for k in ("stop", "target", "entry_lower", "entry_upper")]
    for bar in path[:minute]:
        if bar is None:
            return dict(status="MISSING_WAIT_BAR")
        if bar.volume == 0:
            continue
        invalid, met = hits(bar, stop, target, side)
        if invalid or met:
            return dict(status="STOP_BEFORE_ENTRY" if invalid else "TARGET_BEFORE_ENTRY")
    bar = path[minute]
    if bar is None or bar.volume == 0:
        return dict(status="MISSING_ENTRY_BAR")
    entry = bar.open
    hit = touch(entry, stop, target, side)
    if hit:
        return dict(status=hit + "_BEFORE_ENTRY")
    if not lo <= entry <= hi:
        return dict(status="ENTRY_BAND")
    result = close(path, costs, minute, entry, stop, target, side)
    result.update(
        direction=signal["direction"],
        delay_minutes=minute,
        opposite=close(path, costs, minute, entry, 2 * entry - stop, 2 * entry - target, -side),
    )
    return result


def first_block(result):
    supported = [r for r in result["evaluations"] if "NO_TWO_FRAME_MAJORITY" not in r["blockers"]]
    if not supported:
        return "NO_TWO_FRAME_MAJORITY"
    if len(supported) != 1 or not supported[0]["blockers"]:
        raise ValueError("AMBIGUOUS_VOTE")
    return supported[0]["blockers"][0]


def screen_day(instrument, day, previous, costs, cap, rule, observations, higher):
    arms = {
        arm: dict(
            candidates=0,
            reasons=Counter(),
            directions=Counter(),
            trials={str(d): dict(rejections=Counter(), trade=None) for d in LATENCIES},
        )
        for arm in ARMS
    }
    slots = ready = 0
    counts = {}
    for label, start, length in sessions(instrument, day, previous):
        candles = [observations.get(start + timedelta(minutes=i)) for i in range(length)]
        counts[label] = sum(c is not None for c in candles)
        end = start + timedelta(minutes=length)
        for offset in range(MINUTES, length - 15, 10):
            slots += 1
            at = start + timedelta(minutes=offset)
            history = candles[offset - MINUTES : offset]
            for arm, bucket in arms.items():
                if higher is None or None in history:
                    bucket["reasons"]["HIGHER_TIMEFRAME_MISSING" if higher is None else "MISSING_MINUTE"] += 1
                    continue
                result = propose(arm, history, higher, costs, cap, at, start, end, rule)
                if "input_failure" in result:
                    bucket["reasons"][result["input_failure"]] += 1
                    continue
                ready += int(arm == ARMS[0])
                signal = result["candidate"]
                if not signal:
                    bucket["reasons"][first_block(result)] += 1
                    continue
                bucket["candidates"] += 1
                bucket["directions"][signal["direction"]] += 1
                for delay in LATENCIES:
                    path = bucket["trials"][str(delay)]
                    if path["trade"] is not None:
                        continue
                    attempt = trial(signal, costs, candles[offset : offset + 16], delay)
                    if attempt["status"] in ("CLOSED", "UNRESOLVED"):
                        path["trade"] = {**attempt, "time": at.isoformat()}
                    else:
                        path["rejections"][attempt["status"]] += 1
    return dict(
        trading_day=day.isoformat(),
        instrument=instrument,
        source_minutes=len(observations),
        phase_minutes=counts,
        slots=slots,
        ready=ready,
        arms=arms,
        higher=None
        if higher is None
        else dict(
            previous=higher.previous_date.isoformat(),
            week_begin=higher.week_start.isoformat(),
            week_end=higher.week_end.isoformat(),
            days=higher.trading_days,
        ),
    )
