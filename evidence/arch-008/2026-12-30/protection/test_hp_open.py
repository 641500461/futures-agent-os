"""Unit tests of timestamp ordering, independent of the real secondary input."""

import pytest
import hp_open_source as source
from hp_rules import CU, DAYS
from hp_paths import market


def test_all_exits_and_no_duplicate_checks():
    covered = [(i, k) for job in source.jobs() for i, k in job["events"]]
    assert set(covered) == set(source.opportunities()) and len(covered) == 77
    assert all(j["through"] - j["first"] <= 16 for j in source.jobs())


@pytest.mark.parametrize("side", (-1, 1))
def test_later_clock_with_active_stop(side):
    i = DAYS.index("2025-12-12")
    t = market.minute(DAYS[i], 1260)
    op = 7000000
    e = dict(side=side, i=i, j=i + 1, k="FN21", stop=-20000)
    u = e["u"] = dict(
        start=t - 630,
        through=DAYS[i + 1],
        end=t,
        trace=[[t, 0, t, 0, t]],
        marks=[[0], [0]],
        reason="night",
        gap=0,
        thin=0,
        margin=op,
        worst=-10000,
        costs=source.charges(e, op, op),
    )

    def row(j, a, b, c, d):
        return [t + j, 0, *[op + 1000 * side * z for z in (a, b if side > 0 else c, c if side > 0 else b, d)], 30, 10]

    tape = {t: row(0, 0, 1, -2, 1), t + 1: row(1, 2, 3, -5, 2)}
    assert source.applied(u, source.delayed(e, tape, op, 0)) == u
    close = source.delayed(e, tape, op, 1)
    assert close["reason"] == "night" and close["last_mark"] == 10000
    stop = source.delayed(e, tape, op, 3)
    assert stop["reason"] == "stop" and stop["last_mark"] == -20000 and not stop["gap"]
    tape[t + 1] = row(1, -6, 2, -6, 1)
    gap = source.delayed(e, tape, op, 1)
    assert gap["reason"] == "stop" and gap["last_mark"] == -30000 and gap["gap"] == 1
    assert u["end"] == t and u["marks"] == [[0], [0]] and market.grid(CU, DAYS[i]) == 1000
