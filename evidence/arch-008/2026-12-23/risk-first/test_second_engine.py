"""Unit tests use deliberately artificial prices only. The study never imports these fixtures."""

from __future__ import annotations
from datetime import date, timedelta
import json
from random import Random

import numpy as np
import pytest

from riskbase import old, src, NAMES
from triggers import history, serialize, features, slot
from intraday import projection
from check_arithmetic import bars_dict, arithmetic, context_at, background


def minute_strip(start, n, step=100, seed=17, anchor=5000):
    gen = Random(seed)
    rows = []
    cl = anchor
    for j in range(n):
        o = cl + gen.choice((0, 0, 0, 1, -1, -2, 2))
        cl = o + gen.randint(-4, 4)
        rows.append(
            [
                start + j,
                j,
                o * step,
                (max(o, cl) + gen.randint(1, 6)) * step,
                (min(o, cl) - gen.randint(1, 6)) * step,
                cl * step,
                gen.randint(1, 8),
                gen.randint(0, 200),
            ]
        )
    return np.asarray(rows, dtype=np.int64)


def combine(data, n):
    return {
        int(v[0, 0]): (int(v[0, 2]), max(v[:, 3]), min(v[:, 4]), int(v[-1, 5]), sum(v[:, 6]), int(v[-1, 7]))
        for v in data.reshape(-1, n, 8)
    }


@pytest.mark.parametrize("p", NAMES)
@pytest.mark.parametrize("d", [date(2021, 5, 13), date(2026, 11, 30)])
def test_two_fee_and_fill_engines(p, d):
    prev = d - timedelta(days=3 if d.weekday() == 0 else 1)
    unit = old.tick(p, d)
    rule = "fade"
    t = slot(d, prev, rule)
    deadline = src.minute_id(d, 14, 55)
    seen = set()
    for seed in range(18):
        b = minute_strip(t - 15, deadline - t + 18, unit, seed)
        if seed == 1:
            b[18, 6] = 0
        if seed == 2:
            b[19, 3] += 200 * unit
            b[19, 4] -= 200 * unit
        if seed == 3:
            b[21, 2:6] += 200 * unit
        if seed == 4:
            b[15:, 2:6] = b[14, 5]
            b[-3:, 6] = 0
        entries = bars_dict(b)
        for side in (1, -1):
            q = projection(p, d, prev, rule, side, b[:15], 5000 * unit, b)
            independent = arithmetic(p, d.isoformat(), side, 5000 * unit, entries, t, deadline, rule, False)
            assert json.loads(json.dumps(q)) == independent
            seen.update(result if isinstance(result, str) else result.kind for result in q[1])
    assert "stop" in seen and "no_exit" in seen


@pytest.mark.parametrize("rule", ("drive", "night", "fade", "lunch"))
def test_independent_timeframes_and_future_bar_mutation(rule):
    d = date(2026, 11, 30)
    prev = date(2026, 11, 27)
    seq = [d - timedelta(days=k) for k in range(39, 0, -1) if (d - timedelta(days=k)).weekday() < 5]
    ds = minute_strip(0, len(seq) + 1)
    ds[:, 0] = [src.minute_id(day) for day in seq + [d]]
    dc = history(d, ds, seq)
    stats = background(d, ds)
    assert serialize(dc[0]) == stats[0] and dc[1:] == stats[1:]
    night = minute_strip(src.minute_id(prev, 21), 120)
    am = minute_strip(src.minute_id(d, 9), 75)
    late = minute_strip(src.minute_id(d, 10, 30), 60)
    pm = minute_strip(src.minute_id(d, 13, 30), 90)
    b = np.vstack([night, am, late, pm])
    t = slot(d, prev, rule)

    def snapshot():
        return features(d, prev, rule, b[b[:, 0] < t], dc, None)[0]

    first = snapshot()
    t2, check = context_at(d, prev, rule, combine(b, 5), combine(b, 15), bars_dict(b), dc[1], dc[2])
    assert t2 == t and check == serialize(first)[:-1]
    b[b[:, 0] >= t, 2:6] += 20000
    assert snapshot() == first
