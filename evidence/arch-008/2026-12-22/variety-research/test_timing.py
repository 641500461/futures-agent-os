import random
from collections import Counter

import pytest
from intervals import Leg
from pack import evaluate, unpack
from timing import measure, segments, shift


def test_rotate_preserves_quarter_delivery_unavailable_and_terminal():
    days = [
        "2025-03-27",
        "2025-03-28",
        "2025-03-31",
        "2025-04-01",
        "2025-04-02",
        "2025-04-03",
        "2025-04-04",
        "2025-04-07",
        "2025-04-08",
    ]
    book = {d: dict(contract="a" if i < 5 or i > 6 else "b") for i, d in enumerate(days)}
    ready = [1, 0, 1, 1, 1, 1, 1, 1, 1]
    parts = segments(book, ready, "SW")
    assert parts == [(0, 2), (3, 4), (5, 6), (7,)] and segments(book, ready, "AD")[-1] == (7, 8)
    original = (1, 0, -1, 0, 1, -1, 0, 1, -1)
    rng = random.Random(20261222)
    counters = [Counter(original[i] for i in ix) for ix in parts]
    changed = 0
    for _ in range(100):
        shifted = shift(original, parts, rng)
        assert shifted[1] == 0 and shifted[8] == -1
        changed += shifted != original
        assert counters == [Counter(shifted[i] for i in ix) for ix in parts]
    assert 0 < changed < 100


def synthetic(outlier="valid", signs="+00-+"):
    rows = []
    for i, signal in enumerate(signs):
        leg = Leg(800 * (i + 1), 300, 300, 500, 500, 300, 300, 200, 200, 0, 0, 0, 0, -200, 70000, 0)
        if i == 2 and outlier != "valid":
            leg = outlier
        rows.append([f"2025-01-{i + 1:02}", "DCE.c2505", 1, 31, signal, {"ON": [leg] * 4}])
    p = "DCE.c"
    book = unpack(p, dict(signals=["on_week"], records=rows))
    return (p, book, "on_week", evaluate(p, book, "on_week")[1]["base"].metrics, 909)


def test_control_matches_intervals_and_fees():
    args = synthetic()
    m = measure(*args, draws=100)
    assert m == measure(*args, draws=100)
    assert m["valid"] and m["signals"] == m["intervals"] == m["trades"] == 2
    assert m["original"] == 800 * (2 + 5) - 1200
    assert m["movable"] == 1 and m["low"] < m["high"] and m["ties"] >= m["unchanged"] > 0
    with pytest.raises(ValueError, match="TIMING_BASE_MISMATCH"):
        measure(*args[:3], {}, 1)


@pytest.mark.parametrize("state", ["unfilled", "unresolved", "immobile"])
def test_incomparable_tapes_get_no_rank(state):
    args = synthetic(state) if state != "immobile" else synthetic(signs="+++++")
    m = measure(*args, draws=100)
    assert not m["valid"] and "strict" not in m and "median" not in m
    assert m["interrupted"] > 0 if state == "unresolved" else (m["different_exposure"] > 0 or m["movable"] == 0)
