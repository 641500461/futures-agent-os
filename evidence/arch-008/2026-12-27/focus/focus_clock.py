"""Minute sensitivity of frozen copper signals. Store only execution effects, no market bars."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
from focus_rules import HERE, DAYS, CU, WORK, require, market, src, prior, read
from focus_source import part, ARCHIVE, spans
from spread_signals import observed, terms, sign, width_rank
from spread_audit import LAST
from native import facts, schedule
from fine_ledger import settlement

PLAN = read(HERE / "clock-plan.json")
SET = PLAN["scope"]
KEY = "C5"
TIMES = range(630, 646)
DIR = WORK / "cu_minutes"
DATA = HERE / "clock-paths.json.gz"
require(
    SET["product"] == CU
    and SET["key"] == KEY
    and SET["seconds"] == [60, 86400]
    and [DAYS[0], DAYS[-1]] == [SET["first"], SET["end"]],
    "CLOCK_PLAN",
)


@lru_cache(maxsize=1)
def triggers():
    out = {}
    for n, (a, b, _, _) in enumerate(spans()):
        r = read(part(ARCHIVE, n))
        for i, v in zip(range(a, b), r["series"], strict=True):
            require(v["day"] == DAYS[i], "CLOCK_DATE")
            q = v["markets"][CU]
            if isinstance(q, dict) and KEY in q["codes"]:
                out[i] = q
    require(len(out) == SET["signals"], "COPPER_REQUESTS")
    return out


def until(i):
    s = prior.lots(CU, DAYS[i])[0]
    return next(j for j in range(i, i + 9) if j in LAST or prior.lots(CU, DAYS[j])[0] != s or j == i + 8)


def group(indices, end):
    batches = []
    current = []
    for i in indices:
        last = end(i)
        if current and (last - current[0] >= 17 or DAYS[last][:4] != DAYS[current[0]][:4]):
            batches.append(tuple(current))
            current = []
        current.append(i)
    if current:
        batches.append(tuple(current))
    require([i for b in batches for i in b] == list(indices), "CLOCK_PARTITIONS")
    return tuple(batches)


@lru_cache(maxsize=1)
def batches():
    return group(tuple(triggers()), until)


def wanted(indices):
    periods = {}
    for i in indices:
        s = prior.lots(CU, DAYS[i])[0]
        require(s == triggers()[i]["event"]["months"][0], "CHOSEN_CONTRACT")
        periods.setdefault(s, set()).update(range(i, until(i) + 1))
    return periods


def aggregate(rows):
    require(rows and rows[-1][0] - rows[0][0] == len(rows) - 1, "MINUTE_GRID")
    return (rows[0][0], 0, *facts(rows))


def read_tape(api, s, dates, end):
    """Retrieve active sessions plus warmup; use native 1m and 1d only."""
    lo = min(dates)
    size = (end - lo + 5) * 465
    require(0 < size <= 10000 and lo >= 62, "SIZE")
    left = market.minute(DAYS[lo - 1], 1260)
    upper = market.minute(DAYS[end], 901)
    begin = market.minute(DAYS[lo - 61])
    lower = api.get_kline_serial(s, 86400, data_length=end - lo + 68)
    daily = src.bars(lower, begin, upper, 86400)
    d = {r[0]: r for r in daily.tolist()}
    small = api.get_kline_serial(s, 60, data_length=size)
    rows = src.bars(small, left, upper, 60)
    stamps = rows[:, 0]
    tape = {}
    for j in sorted(dates):
        slots = schedule(DAYS, j, prior.lots(CU, DAYS[j])[1])
        block = rows[stamps.searchsorted(slots[0]) : stamps.searchsorted(slots[-1] + 15)].tolist()
        require([r[0] for r in block] == [t + k for t in slots for k in range(15)], "SESSION_MINUTES")
        require(list(facts(block)) == d[market.minute(DAYS[j])][2:], "MINUTE_VS_DAY")
        require(all(all(q % market.grid(CU, DAYS[j]) == 0 for q in r[2:6]) for r in block if r[6]), "TICK_SIZE")
        tape[j] = block
    return d, tape


def verify_signal(i, daily, mins):
    """Rebuild the 10:00 input from independent minute and same-month daily readings."""
    previous = [daily[market.minute(DAYS[j])] for j in range(i - 61, i)]
    start = market.minute(DAYS[i], 540)
    hour = [b for b in mins if start <= b[0] < start + 60]
    am = [aggregate(hour[k : k + 15]) for k in range(0, 60, 15)]
    event = triggers()[i]["event"]
    series = observed_index(i, event["months"][0], previous, am)
    side = event["side"]
    require(width_rank(series.closes) == triggers()[i]["facts"]["rank"] <= 12, "COEFFICIENT")
    require(sign(series.ref - am[0][2]) == side and (series.ref - am[-1][2]) * side >= 0, "BREAK_SIGN")
    require((series.ref - previous[-1][3 if side > 0 else 4]) * side > 0, "DAILY_BREAK")
    order = terms(series, None, side)
    require(order.risk == event["risk"] and order.reserve == event["reserve"], "MINUTE_RISK")
    return order


def observed_index(i, s, history, am):
    class Clock:
        days = DAYS

    return observed(Clock, i, CU, s, history, am)


def grouped(day, minutes):
    require(minutes in (1, 5), "CLOCK")
    if minutes == 1:
        return [b for b in day if b[6] > 0]
    return [aggregate(day[i : i + 5]) for i in range(0, len(day), 5) if any(b[6] for b in day[i : i + 5])]


def execute(i, plan, tape, slot, end):
    """One fixed opportunity. Trade at a specific minute, settle a stop using the first adverse open."""
    require(slot in TIMES and plan.products == (CU,), "CU_ENTRY")
    first = market.minute(DAYS[i], slot)
    side = plan.dirs[0]
    symbol = plan.symbols[0]
    bar = next((r for r in tape[i] if r[0] == first), None)
    if not bar:
        return "empty"
    entry = bar[2]
    if abs(entry - plan.refs[0]) > plan.bands[0]:
        return "band"
    fee, rate, scale = market.costs(CU)
    mult = fee.mult * side
    watermark = entry * side
    stop = watermark - plan.distance
    marks = []
    basis = peak = entry
    adverse = 0
    for j in range(i, end + 1):
        day = DAYS[j]
        due = "roll" if prior.lots(CU, day)[0] != symbol else "time" if j == i + 8 else ""
        last = None
        for b in tape[j]:
            stamp = b[0]
            if stamp < first:
                continue
            op = b[2] * side
            low = min(b[4] * side, b[3] * side)
            why = due or ("cut" if j in LAST and stamp >= market.minute(day, 885) else "")
            crossing = op <= stop
            breached = low <= stop and not why
            if crossing or breached or why:
                px = b[2] if crossing or why else stop * side
                gross = (px - entry) * mult
                marks.append([(px - basis) * mult])
                require(sum(v[0] for v in marks) == gross and len(marks) == j - i + 1, "POSTED")
                charges = [*settlement(CU, DAYS, i, j, entry, px, side), scale]
                return dict(
                    start=first,
                    end=stamp,
                    through=day,
                    reason="stop" if crossing or breached else why,
                    gap=int(op < stop),
                    thin=int(any(r[6] < 5 or r[3] == r[4] for r in (bar, b))),
                    tie=0,
                    worst=min(adverse, gross),
                    margin=prior.ceil(max(peak, px) * fee.mult * rate, 10000),
                    costs=[charges],
                    marks=marks,
                )
            last = b[5]
            adverse = min(adverse, (low - entry * side) * fee.mult)
            peak = max(peak, b[3])
        require(last is not None and not due and j not in LAST, "NO_MARK")
        marks.append([(last - basis) * mult])
        watermark = max(watermark, last * side)
        stop = max(stop, watermark - plan.trail)
        basis = last
    raise ValueError("INCOMPLETE")


def project(indices, api, pace):
    symbols = wanted(indices)
    end = max(map(until, indices))
    src.specs(api, {s: CU for s in symbols})
    out = {}
    stats = Counter()
    for s, dates in sorted(symbols.items()):
        daily, one = read_tape(api, s, dates, end)
        stats["read_days"] += len(one)
        stats["minutes"] += sum(len(row) for row in one.values())
        stats["zero_volume"] += sum(not r[6] for row in one.values() for r in row)
        clocks = {w: {j: grouped(day, w) for j, day in one.items()} for w in (1, 5)}
        for i in indices:
            if i not in one or prior.lots(CU, DAYS[i])[0] != s:
                continue
            plan = verify_signal(i, daily, one[i])
            e = triggers()[i]["event"]
            for t, tag in ((630, "base"), (645, "delay")):
                replay = execute(i, plan, clocks[5], t, until(i))
                old = e["paths"][tag]
                if isinstance(old, dict):
                    old = {k: v for k, v in old.items() if k != "trace"}
                require(replay == old, "FIVE_MINUTE_MISMATCH")
                stats["matched"] += 1
            out[DAYS[i]] = [execute(i, plan, clocks[1], t, until(i)) for t in TIMES]
            stats["signals"] += 1
            pace.pace()
    require(sorted(out) == [DAYS[i] for i in indices], "CLOCK_DAYS")
    return dict(coverage=stats, entries=out)
