"""Check paired block indices against a direct scalar expansion, including partial blocks."""

from math import ceil
import numpy as np
import pytest

from spread_signals import CASES
from spread_statistics import synchronized, grade, WIDTHS, SEED


@pytest.mark.parametrize("width", [3, 5, 7])
def test_direct_sampling(width):
    draws = 341
    x = [100, -240, 0, 1, 8, -9, 0, 2, 13, 113]
    streams = dict(x=x, y=[4 * k for k in x], z=[1] * len(x))
    values = synchronized(streams, width, draws, 4, 8, columns=1)
    assert values == synchronized(dict(reversed(streams.items())), width, draws, 4, 8, columns=3)
    n = len(x)
    rng = np.random.default_rng([*SEED, width])
    amounts = []
    for _ in range(draws):
        offsets = rng.integers(n, size=n // width + 1)
        amounts.append(sum(x[(offsets[i // width] + i % width) % n] for i in range(n)))
    for label, scope in (("low", 1), ("corrected", 4), ("joint", 8)):
        assert values["x"][label] == sorted(amounts)[ceil(draws / (20 * scope)) - 1]
        assert values["y"][label] == 4 * values["x"][label] and values["z"][label] == 10
    assert values["x"]["below"] == sum(m <= 0 for m in amounts)
    with pytest.raises(ValueError, match="TAIL_RANK"):
        synchronized(streams, 3, 10, 4, 8)


def test_gate_cannot_be_overridden_by_blocks_or_a_large_tier():
    periods = [str(y) for y in range(2021, 2027)]
    proto = dict(
        annual=dict.fromkeys(periods, 50000),
        counts=dict.fromkeys(periods, 7),
        halves={y + h: 25000 for y in periods for h in ("H1", "H2")},
        trades=42,
        net=300000,
        ex3=220000,
        margin_call=0,
        over_cap=0,
        breach=0,
        incomplete=False,
    )
    ms = {k: {**proto} for k in CASES}
    ms["reverse"]["net"] = -300000
    bounds = [dict(width=w, low=3, corrected=2, joint=1) for w in WIDTHS]
    assert grade(ms, bounds)["strong"]
    assert not grade(ms, [])["individual"]
    ms["legging"]["net"] = 0
    assert grade(ms, bounds)["economic"] and not grade(ms, bounds)["executable"]
    ms["legging"]["net"] = 1
    ms["stress"]["ex3"] = -1
    assert grade(ms, bounds)["failed"] == ["stress_ex3"]
    ms["stress"]["ex3"] = 1
    ms["delay"]["breach"] = 1
    assert grade(ms, bounds)["failed"] == ["budget"]
    ms["delay"]["breach"] = 0
    bounds[-1]["joint"] = -1
    assert grade(ms, bounds)["family"] and not grade(ms, bounds)["strong"]
