"""Complete calendar restarts, no future fills or final sales credited at the cutoff."""

import pytest
from size_rules import BOTH, DAYS, read, old, build
from size_windows import COUNT, SIZE, OUT, BOOKS, window, report
from transfer_windows import OUTPUT as PRIOR


@pytest.mark.parametrize("cost", BOTH)
def test_exhaustive_fresh_cash_and_previous_single_slot_marks(cost):
    new = read(OUT)
    assert set(new) == set(BOOKS)
    prior = read(PRIOR)[old.WITH_CU][cost]["observations"]
    assert len(prior) == COUNT == len(DAYS) - SIZE + 1 == 1195
    for i, (sample, (_, v, _, held, opened)) in enumerate(zip(new["old5.one"][cost]["paths"], prior, strict=True)):
        assert sample[0] == i and sample[1] == v
        assert sample[3:] == [opened - held, held]
    for t in new.values():
        pairs = t[cost]["paths"]
        assert report(pairs) == t[cost]
        assert all(z <= v and h >= 0 and k >= 0 and (v == z) == (h == 0) for i, v, z, k, h in pairs)


def test_include_completed_round_trips_only():
    x = build()
    results = read(OUT)
    for n, count in (("end.dynamic", 1166), ("end.two", 1174), ("end.three", 1142)):
        t = results[n]["stress"]
        assert t["cash"]["positive"] == count
        assert t["worst_start"] == "2024-09-19" and t["worst_end"] == "2025-09-30"
        assert t["paths"][900] == window(x, n, "stress", 900)
    assert results["end.dynamic"]["stress"]["paths"][900] == [900, -1434120, -1458008, 55, 1]
    assert results["end.dynamic"]["stress"]["both_above"] == 897
