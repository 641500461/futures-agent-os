from __future__ import annotations

from copy import deepcopy
import pytest
from test_learning import create, P, D
from session_source import prior
from session_ledger import ALL
from session_carry import decide, buffer, replay
from session_reconcile import account


def test_carry_funds_are_checked_before_seeing_any_matching_outcome():
    assert decide(60000, 10000, prior.START, 40000, "reserve_or_skip", 1) == "swing"
    assert decide(60000, 10000, prior.START, 40001, "reserve_or_skip", 1) == "reserved"
    assert decide(60000, 10000, prior.START, 40001, "reserve_or_day", 1) == "day"
    assert decide(60000, 10000, prior.START, None, "reserve_or_day", 2) == "reserved"
    assert decide(60000, 10000, prior.START, None, "original_swing", 2) == "swing"
    assert decide(60000, 10000, prior.START - 1000, 40000, "reserve_or_day", 1) == "day"
    assert decide(100001, 10000, prior.START, None, "reserve_or_day", 1) == "budget"
    assert decide(60000, prior.START + 1, prior.START, 0, "reserve_or_day", 1) == "capital"


def test_future_coverage_and_past_label_cutoff():
    sample = [create(f"2022-{1 + i // 25:02d}-{1 + i % 25:02d}") for i in range(30)]
    item = sample[-1][3][0]
    item[0] = [1, 1]
    item[2][3][1][-2] = [-40000]
    assert buffer(P, sample[:-1], 0, 2023) == (29, None)
    assert buffer(P, sample, 0, 2023) == (30, 40000 + 4480 - 9000)
    item[2][3][1] = "band"
    # The other 29 days still lose 5,000 plus 4,480 of costs against a 9,000 estimate.
    assert buffer(P, sample, 0, 2023) == (30, 480)
    with pytest.raises(ValueError, match="FUTURE_EXCESS"):
        buffer(P, [*sample, create()], 0, 2023)


def test_switch_preserves_the_frozen_side_and_uses_only_the_day_path():
    row = create(D)
    expected = deepcopy(row)
    table = {"2023": 100000}
    today = replay(P, [row], ALL["AM1_swing"], table, "reserve_or_day", "base")
    assert today.orders[0].priced.net == -7240 and today.orders[0].side == 1
    assert account(P, "base", today)["executions"] == 1
    assert today.orders[0].micro[0] == "day"
    assert expected == row
    row[3][0][2][3] = None
    skip = replay(P, [row], ALL["AM1_swing"], table, "reserve_or_skip", "base")
    assert not skip.orders and skip.stages["reserved"] == 1
