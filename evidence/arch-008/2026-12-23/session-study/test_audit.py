from copy import deepcopy
import pytest
from session_audit import audit_path, valid
from session_source import prior, grid, costs, minute


def example():
    p = "DCE.c"
    days, maps = prior.dates()
    i = next(j for j, d in enumerate(days) if d > "2025-06-04" and maps[p][d][0] == maps[p][days[j + 1]][0])
    d = days[i]
    tick = grid(p, d) * costs(p)[0].mult
    t = minute(d, 575)
    return p, i, maps[p][d][0], [t, t + 5, "stop", 0, 0, 0, 400000, [-tick], [120, 120, 120, 120, tick, tick]]


def test_audit_rejects_invalid_time_price_unit_and_sensitivity_clock():
    p, i, s, r = example()
    assert audit_path(p, i, s, 0, 0, r) == "stop" and r[1] in valid(p, i)
    with pytest.raises(ValueError, match="PATH_TIME"):
        audit_path(p, i, s, 0, 1, r)
    for location, value, code in (
        (1, r[0] + 1, "PATH_TIME"),
        (2, "roll", "ROLL_DAY"),
        (7, [1], "LOT_MARK"),
        (8, [1] * 6, "CHARGE"),
    ):
        bad = deepcopy(r)
        bad[location] = value
        with pytest.raises(ValueError, match=code):
            audit_path(p, i, s, 0, 0, bad)


def test_audit_rejects_unavailable_exit_instead_of_discarding_loss():
    p, i, s, r = example()
    assert audit_path(p, i, s, 0, 0, "empty") == "empty"
    with pytest.raises(ValueError, match="UNCLOSED_PATH"):
        audit_path(p, i, s, 0, 0, "unresolved")
    r[7].append(0)
    with pytest.raises(ValueError, match="END_YEAR"):
        audit_path(p, i, s, 0, 4, r)
