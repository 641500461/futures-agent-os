"""Retrospective phase-shift controls on one fixed hypothesis. Never supply signals to training or deployment."""

from __future__ import annotations
from itertools import groupby
from random import Random
from math import ceil

from swing_base import START, PRODUCTS, SCOPES, limit, require
from swing_paths import Result, event_id
from swing_rules import POOLS, RULES
from swing_book import price


def groups(frames, key):
    def partition(i):
        v = frames[i]
        return v.year, (int(v.date[5:7]) - 1) // 3, v.symbol

    blocks = []
    for _, g in groupby(range(len(frames)), key=partition):
        ids = [i for i in g if frames[i].ready]
        if ids:
            blocks.append((ids, [frames[i].side.get(key, 0) for i in ids]))
    return blocks


def mapping(p, records, rule):
    family = RULES[rule][0]
    data = {}
    for i, r in enumerate(records):
        if not r.ready:
            continue
        for side in (1, -1):
            event = r.paths[event_id(family, side, "base")]
            if isinstance(event, str):
                continue
            x = Result(*event)
            data[i, side] = (*r.checks[family], i + len(x.marks) - 1, price(p, x, "base").net)
    return data


def replay(scope, blocks, lookup, offsets):
    busy = -1
    cash = START
    fills = 0
    for (days, sides), turn in zip(blocks, offsets, strict=True):
        signs = sides[turn:] + sides[:turn]
        for index, direction in zip(days, signs, strict=True):
            if not direction or index <= busy:
                continue
            entry = lookup.get((index, direction))
            if not entry:
                continue
            risk, reserve, close, pnl = entry
            if reserve > cash or (scope == "budget" and risk > limit(cash)):
                continue
            busy = close
            cash += pnl
            fills += 1
    return cash - START, fills


def compare(p, scope, frames, rule, record, draws=1000, pace=None):
    blocks = groups(frames, rule)
    lookup = mapping(p, frames, rule)
    net, count = replay(scope, blocks, lookup, [0] * len(blocks))
    require((net, count) == (record["net"], record["trades"]), "CONTROL_ZERO_SHIFT")
    random = Random(20261223 + 1000 * SCOPES.index(scope) + 100 * PRODUCTS.index(p) + POOLS[p].index(rule))
    movable = sum(len(set(sides)) > 1 for _, sides in blocks)
    daily = []
    for k in range(draws):
        daily.append(replay(scope, blocks, lookup, [random.randrange(len(q)) for q, _ in blocks]))
        if pace and k % 160 == 159:
            pace.pace()
    daily.sort()
    counts = sorted(n for _, n in daily)
    losses = sum(v < net for v, _ in daily)
    return dict(
        original=net,
        n=count,
        blocks=len(blocks),
        movable=movable,
        draws=draws,
        median=daily[(draws - 1) // 2][0],
        q95=daily[ceil(draws * 0.95) - 1][0],
        below=losses,
        tied=sum(v == net for v, _ in daily),
        tail=round((draws - losses + 1) / (draws + 1), 6),
        min_trades=counts[0],
        median_trades=counts[(draws - 1) // 2],
        max_trades=counts[-1],
    )
