"""One-lot intraday bracket. All monetary values, including unit prices in memory, are integer fen."""

from __future__ import annotations

from functools import lru_cache
from typing import NamedTuple
import numpy as np
from riskbase import DELAYS, terms, fee_mult, require, old, src
from triggers import slot


class Gate(NamedTuple):
    risk: int
    reward: int
    margin: int
    capital: int
    stop_ticks: int
    band_ticks: int
    target_ticks: int


class Plan(NamedTuple):
    anchor: int
    width: int
    stop: int
    target: int
    side: int
    gate: Gate


class Result(NamedTuple):
    end: int  # Minutes from the signal, includes the entry delay
    kind: str
    gross: int
    fee: int
    fee2: int
    slip: int  # round trip, one tick per side
    jump: int
    thin: int
    both: int
    risk: int
    capital: int
    project: int
    margin: int


@lru_cache(maxsize=None)
def economics(product):
    return terms(product)


def fees(p, side, entry, out, tick, skid):
    mult, _, _, opening, today, prior = economics(p)
    n = (entry + side * tick * skid) * mult
    exit_n = (out - side * tick * skid) * mult
    a = old.ratio(n, opening)
    b = old.ratio(exit_n, today)
    return a + max(b, old.ratio(exit_n, prior)), a + b


def capital(p, price, tick):
    mult, long, short, opening, _, _ = economics(p)
    # Use the higher applicable rate and reserve a two-tick price increase even for shorts.
    notional = (price + 2 * tick) * mult
    margin = (notional * max(long, short) + 9999) // 10000
    return margin, margin + fee_mult(p) * old.ratio(notional, opening)


def stressed(p, side, price, px, tick):
    k = economics(p)[0]
    return ((px - price) * side - 4 * tick) * k - fee_mult(p) * fees(p, side, price, px, tick, 2)[0]


def protect(p, side, tick, bar, rule, previous, *, reverse=False):
    """Fix these levels before seeing the next print. Never move the stop to fit cash."""
    require(side in (-1, 1) and len(bar) == 15, "PROTECTION_INPUT")
    c = int(bar[-1, 5])
    lo, hi = int(bar[:, 4].min()), int(bar[:, 3].max())
    extreme = lo if side == 1 else hi
    distance = max(4 * tick, side * (c - extreme) + tick)
    width = min((distance // tick - 1) // 2, max(1, ((hi - lo) + 4 * tick - 1) // (4 * tick))) * tick
    stop = c - side * distance
    gain = distance * 2
    # Counter-trend trades cannot assume profit beyond the reference they are reverting to.
    if rule in ("gap", "snap", "lunch") and not reverse:
        remaining = side * (int(previous) - c)
        gain = min(gain, remaining // tick * tick)
    target = c + side * gain
    require(min(stop, target, c - width) > 2 * tick and distance % tick == 0, "BAD_LEVEL")
    worst = c + side * width
    margin, needed = capital(p, c + width, tick)
    gate = Gate(
        -stressed(p, side, worst, stop, tick),
        stressed(p, side, worst, target, tick),
        margin,
        needed,
        distance // tick,
        width // tick,
        gain // tick,
    )
    return Plan(c, width, stop, target, side, gate)


def touches(rows, plan):
    ok = rows[:, 6] > 0
    if plan.side == 1:
        return ok & (rows[:, 4] <= plan.stop), ok & (rows[:, 3] >= plan.target)
    return ok & (rows[:, 3] >= plan.stop), ok & (rows[:, 4] <= plan.target)


def path(p, tick, plan, minute, at, deadline, delay):
    """The signal cannot depend on these rows. Unknown exits make a path incomplete."""
    require(delay in DELAYS and at + delay < deadline, "DELAY_RANGE")
    before = old.span(minute, at, at + delay)
    if len(before) != delay:
        return "gap_before"
    if any(x.any() for x in touches(before, plan)):
        return "expired"
    future = old.span(minute, at + delay, deadline + 3)
    if not len(future) or future[0, 0] != at + delay or future[0, 6] <= 0:
        return "no_print"
    entry = int(future[0, 2])
    if abs(entry - plan.anchor) > plan.width:
        return "band"
    side = plan.side
    risk = -stressed(p, side, entry, plan.stop, tick)
    m, needed = capital(p, entry, tick)
    require(0 < risk <= plan.gate.risk and needed <= plan.gate.capital, "ENTRY_RISK")
    book = future[: future[:, 0].searchsorted(deadline)]
    loss, win = touches(book, plan)
    indices = np.flatnonzero(loss | win)
    jump = both = 0
    if len(indices):
        i = int(indices[0])
        out = book[i]
        o = int(out[2])
        if side * (o - plan.stop) <= 0:
            price, why = o, "stop"
            jump = int(price != plan.stop)
        elif side * (o - plan.target) >= 0:
            price, why = plan.target, "target"
        elif loss[i]:
            price, why = plan.stop, "stop"
            both = int(win[i])
        else:
            price, why = plan.target, "target"
    else:
        sliced = future[len(book) :]
        seen = np.flatnonzero(sliced[:, 6] > 0)
        if not len(seen):
            return "no_exit"
        out = sliced[int(seen[0])]
        price, why = int(out[2]), "time"
    k = economics(p)[0]
    fee, original = fees(p, side, entry, price, tick, 1)
    fee2, _ = fees(p, side, entry, price, tick, 2)
    return Result(
        int(out[0]) - at,
        why,
        (price - entry) * k * side,
        fee,
        fee2,
        2 * tick * k,
        jump,
        int(min(future[0, 6], out[6]) < 5),
        both,
        risk,
        needed,
        original,
        m,
    )


def projection(p, d, prev, rule, side, q, prior, bars, reverse=False):
    at = slot(d, prev, rule)
    tick = old.tick(p, d)
    plan = protect(p, side, tick, q, rule, prior, reverse=reverse)
    # Only potential executions for positive net targets. Account limits are applied by sequential replay.
    paths = (
        [path(p, tick, plan, bars, at, src.minute_id(d, 14, 55), lag) for lag in DELAYS] if plan.gate.reward > 0 else []
    )
    return [plan.gate, paths]
