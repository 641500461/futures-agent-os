"""Condition on the P2 trigger dates. Shuffle within calendar years before admission and occupancy."""

from __future__ import annotations

from types import SimpleNamespace
import numpy as np

from spread_source import START, YEARS, require
from spread_account import Panel, operate, metrics
from spread_eval import validate_book
from cashbook import price

COUNT = 100_000
LIMIT = 10_000
POST = YEARS[2:]
TEST = {y: ("P2", LIMIT) for y in POST}


def trials(x):
    return [(i, v) for i, v in enumerate(x.tables["P2"]) if v and int(x.days[i][:4]) in POST]


def signs(events, x, n):
    """Keep the original, all short and all long as the first three columns for reconciliation."""
    require(n > 0 and events, "SIGN_SAMPLE")
    sides = np.array([e["side"] for _, e in events], dtype=np.int8)
    require(bool(np.all(np.abs(sides) == 1)), "DIRECTION")
    year = np.array([int(x.days[i][:4]) for i, e in events])
    require(set(year) <= set(POST), "PRE_TRAINING")
    data = np.empty((len(events), n + 3), dtype=np.int8)
    data[:, 0], data[:, 1], data[:, 2] = sides, -1, 1
    for y in POST:
        ids = np.flatnonzero(year == y)
        if not len(ids):
            continue
        gen = np.random.default_rng([20261225, 11, y])
        block = np.broadcast_to(sides[ids], (n, len(ids)))
        # Permute each draw independently. Never change the number of prospective longs in a year.
        sample = gen.permuted(block, axis=1)
        require(bool(np.all(sample.sum(axis=1) == sides[ids].sum())), "NONCONSTANT_COUNT")
        data[ids, 3:] = sample.T
    return data


def scalar(x, events, directions, case):
    require(case in ("base", "stress"), "CONTROL_COST")
    pool = list(x.tables["P2"])
    for (i, e), side in zip(events, directions, strict=True):
        require(side in (-1, 1), "DIRECTION")
        if side != e["side"]:
            pool[i] = {**e, "side": int(side), "paths": {"base": e["paths"]["reverse"]}}
    book = operate(Panel(x.days, {"P2": tuple(pool)}), case, policy=TEST)
    validate_book(book, case)
    require(not book.incomplete, "UNCLOSED_CONTROL")
    return metrics(book)


def amounts(e, case, side):
    path = e["paths"]["base" if side == e["side"] else "reverse"]
    if isinstance(path, str):
        require(path in ("band", "empty"), "CONTROL_PRICING")
        return 0, 0
    cash = price(SimpleNamespace(**path), case)
    return cash.net, len(cash.pnl)


def simulate(events, draws, case):
    require(case in ("base", "stress") and len(draws) == len(events), "SCENARIOS")
    n = draws.shape[1]
    busy = np.full(n, -1, dtype=np.int32)
    wallet = np.full(n, START, dtype=np.int64)
    orders = np.zeros(n, dtype=np.int32)
    for (i, e), directions in zip(events, draws, strict=True):
        if e["risk"] > 100 * LIMIT:
            continue
        # A single 1% budget per decision. The cash value of a held path cannot be used until release.
        admitted = (busy < i) & (wallet >= max(e["risk"] * 100, e["reserve"]))
        for side in (-1, 1):
            net, length = amounts(e, case, side)
            if not length:
                continue
            hit = admitted & (directions == side)
            busy[hit] = i + length - 1
            wallet[hit] += net
            orders[hit] += 1
    return wallet - START, orders


def orientation(x, main, pace, n=COUNT):
    opportunities = trials(x)
    draws = signs(opportunities, x, n)
    count = {}
    for year in POST:
        raw = [e["side"] for i, e in opportunities if int(x.days[i][:4]) == year]
        count[str(year)] = dict(short=raw.count(-1), long=raw.count(1))
    result = dict(triggers=len(opportunities), yearly=count, draws=n, scenarios={})
    for case in ("base", "stress"):
        profit, orders = simulate(opportunities, draws, case)
        controls = {}
        for col in sorted({0, 1, 2, 3, 4, 5, n // 2, n + 2}):
            m = scalar(x, opportunities, draws[:, col], case)
            require((m["net"], m["trades"]) == (profit[col], orders[col]), "SCALAR_BALANCE")
            if col < 3:
                controls[("observed", "short", "long")[col]] = m
        require(controls["observed"] == main[case], "REPLACED_ORIENTATION")
        values = profit[3:]
        q = np.sort(values)
        controls.update(
            below=int(np.count_nonzero(values < profit[0])),
            equal=int(np.count_nonzero(values == profit[0])),
            above=int(np.count_nonzero(values > profit[0])),
            quantiles={str(k): int(q[(n - 1) * k // 100]) for k in (1, 5, 25, 50, 75, 95, 99)},
            count_range=[int(np.min(orders[3:])), int(np.max(orders[3:]))],
        )
        result["scenarios"][case] = controls
        if pace:
            pace.pace()
    return result
