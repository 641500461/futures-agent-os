"""Pre-outcome unit tests for rules and exit precedence."""

import pytest
import reg_rules as r
import reg_paths as exits
from protect_paths import action_at


def test_entry_state_uses_46_prior_windows_and_no_tie_lookahead():
    c = [100] * 61
    assert r.volatility(c, [4] * 60) == dict(rank=0, level=-1, expansion=0)
    for count in (15, 16, 30, 31, 46):
        v = r.volatility([101] * count + [100] * (61 - count), [4] * 60)
        assert v == dict(rank=max(0, count - 14), level=int(count - 14 > 30) - int(count - 14 <= 15), expansion=0)
        v = r.volatility([101] * (14 + count) + [100] * (47 - count), [4] * 60)
        assert v == dict(rank=count, level=int(count > 30) - int(count <= 15), expansion=0)
    assert r.volatility(c, [4] * 55 + [1] * 5)["expansion"] == -1
    assert r.volatility(c, [4] * 55 + [9] * 5)["expansion"] == 1
    with pytest.raises(ValueError):
        r.volatility(c + [101], [10] * 60)


def test_failure_waits_for_close_and_requires_strict_inequality():
    rows = [[None, None, None, 105, 95, 100]] * 10
    assert exits.failure(rows, 105, -1, False) == (False, True)
    assert exits.failure(rows, 105, -1, True) == (True, True)
    assert exits.failure(rows, 100, -1, True) == (False, False)
    assert exits.failure(rows, 106, -1, False) == (True, True)
    assert exits.failure(rows, 94, 1, False) == (True, True)
    assert action_at(-109, -95, -108, -105, None, "invalid", 0) == (-108, "stop", 1, 0)
    assert action_at(-110, -96, -101, -105, None, "invalid", 0) == (-101, "invalid", 0, 0)


def test_target_fill_requires_executable_prices_and_intrabar_stop_wins():
    assert action_at(89, 125, 100, 90, 110, "", 0) == (90, "stop", 0, 1)
    assert action_at(94, 110, 102, 90, 110, "", 1) is None
    assert action_at(94, 111, 102, 90, 110, "", 1) == (110, "target", 0, 0)
    assert action_at(98, 130, 125, 90, 110, "", 0) == (110, "target", 0, 0)


def test_frozen_limits():
    assert r.CAP == 5000 and r.TIERS[r.PP] == 1500 and r.TIERS[r.CF] == r.TIERS[r.CU] == 5000
    assert r.GROUP == (r.CF, r.CU, r.PP)
    assert len(r.NAMES_BY[r.PP]) == len(r.NAMES_BY[r.CF]) == 8
    assert not r.throttle(r.CF, 81, 72) and r.throttle(r.CF, 82, 72)
