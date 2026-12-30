"""Small deterministic execution probes. Fixtures do not form part of the historical sample."""

from types import SimpleNamespace

import pytest
import hp_rules as r
import hp_paths as h


def test_fixed_scope_and_amounts():
    assert len(r.BENCH) == 93 and len(r.TRIAL) == 51 and len(r.SUPPLEMENT) == 37
    assert (r.TIERS[r.CF], r.TIERS[r.CU], r.TIERS[r.PP], r.CAP) == (5000, 5000, 1500, 5000)
    assert r.PLAN["inputs"]["seconds"] == [300, 86400] and r.PLAN["dates"] == ["2021-01-04", "2026-12-21"]
    assert not any(r.PLAN[k] for k in ("change_weekly", "order_authority", "promotion_eligible"))
    for p, step, full in [(r.CU, 1000, 5000), (r.CF, 500, 2500), (r.PP, 100, 500)]:
        fee, margin, shock = h.market.costs(p)
        assert (fee.mult, margin, shock) == (5, 2000, 2)
        assert all(h.market.grid(p, d) == step for d in r.DAYS)
        assert step * fee.mult == full


def test_tightening_is_monotone_and_signed_on_grid():
    for direction in [1, -1]:
        entry = direction * 1000
        assert h.half_lock(entry - 80, entry, entry + 79, 80, 10) == entry - 80
        assert h.half_lock(entry - 80, entry, entry + 90, 80, 10) == entry + 40
        assert h.half_lock(entry + 60, entry, entry + 90, 80, 10) == entry + 60
        assert h.end_stop("lock", entry - 80, entry, entry + 160, entry + 160, 80, 10) == entry
        assert h.end_stop("tight", entry - 80, entry, entry + 160, entry + 160, 80, 10) == entry + 80
        assert h.end_stop("half_day", entry - 80, entry, entry + 130, entry + 130, 80, 10) == entry + 60
        for width in range(10, 420, 10):
            raised = h.end_stop("atr", entry - 80, entry, entry + 360, entry + 360, 80, 10, width)
            assert raised == entry + 360 - max(80, min(240, width))
            assert h.end_stop("atr", raised, entry, entry + 360, entry + 240, 80, 10, 500) >= raised


def test_friday_split_equality_and_week_boundaries():
    for v in (-10, 0, 90, 100, 200):
        assert sorted(h.friday_instruction(mode, v, 100) for mode in ("weak", "strong")) == [0, 885]
    assert h.friday_instruction("strong", 100, 100) == 885
    assert h.friday_instruction("weak", 100, 100) == 0
    assert h.friday_instruction("n00", 0, 1) == 1440 + 45
    assert r.throttle(r.PP, 5, 4) and not r.throttle(r.PP, 4, 3)
    assert r.throttle(r.CF, 98, 88) and not r.throttle(r.CF, 97, 88)


def replay(mode, rows, *, side=1, p=r.CU, quarter=False):
    """Friday/Monday laboratory clock, prices expressed in full ticks relative to entry."""
    days = ["2025-12-12", "2025-12-15"]
    tick = h.market.grid(p, days[0])
    op = (6500 if p == r.CU else 7200) * tick
    name = p + "2601"
    tape = {}
    for j, values in enumerate(rows):

        def row(x):
            t, o, m, n, c = x
            return (
                h.market.minute(days[0], t),
                0,
                *[op + tick * side * z for z in (o, m if side > 0 else n, n if side > 0 else m, c)],
                20,
                0,
            )

        tape[j, p, name] = {row(v)[0]: row(v) for v in values}
    entry = SimpleNamespace(
        products=(p,), symbols=(name,), dirs=(side,), refs=[op], distance=tick * 10, bands=[tick * 4]
    )
    x = SimpleNamespace(
        days=days, primary=lambda j, p: name, final=set(), bars={z: tuple(v.values()) for z, v in tape.items()}
    )
    result = {}
    path = h.trajectory(x, tape, 0, entry, mode, 12, 630, trace=True, close_at=885, quarter=quarter, record=result)
    return path, result


@pytest.mark.parametrize("side", [-1, 1])
def test_active_stop_precedes_closing_mark(side):
    path, proof = replay("half_q.none", [[(630, 0, 15, -9, 15), (645, 15, 16, 5, 10)]], side=side, quarter=True)
    assert path["reason"] == "stop" and path["end"] - path["start"] == 15
    assert path["marks"] == [[7 * 5000]]
    assert proof["updates"] == [[path["end"], "quarter", -50000, 35000, 75000, 0]]
    # An active stop on the same bar precedes a favorable later close.
    original, trace = replay("half_q.none", [[(630, 0, 15, -10, 15)]], side=side, quarter=True)
    assert original["marks"] == [[-50000]] and not trace["updates"]


def friday():
    return [(630, 0, 2, -1, 0), (865, 0, 4, -1, 3), (870, 3, 11, 2, 10), (885, 10, 11, 3, 4), (895, 4, 5, 3, 4)]


def test_friday_uses_only_1430_close_and_short_gap_has_priority():
    path, proof = replay("lock.weak", [friday()])
    assert path["reason"] == "review" and path["end"] - path["start"] == 255
    assert proof["decisions"][0][1] == 3 * 5000
    later = [(1260, -15, -11, -16, -12)]
    path, _ = replay("lock.n21", [friday(), later], side=-1)
    assert path["reason"] == "stop" and path["gap"] == 1 and sum(map(sum, path["marks"])) == -15 * 5000
    assert path["through"] == "2025-12-15" and path["end"] - path["start"] == 630


@pytest.mark.parametrize("rule,until", [("n21", 1260), ("n22", 1320), ("n00", 1485), ("night_weak", 1335)])
def test_night_wall_clock_and_exchange_day(rule, until):
    night = [(t, 2, 5, 1, 2) for t in (1260, 1315, 1320, 1335, 1485, 1495)]
    path, _ = replay("lock." + rule, [friday(), night])
    assert path["reason"] == "night" and path["end"] - path["start"] == until - 630
    assert path["through"] == "2025-12-15" and len(path["carry"]) == 1
    monday = [(3 * 1440 + 540, 1, 4, -2, 2)]
    if rule != "night_weak":
        alt, _ = replay("lock." + rule, [friday(), monday])
        assert alt["end"] == h.market.minute("2025-12-15", 540) and alt["reason"] == "night"


def test_intraday_pp_has_no_overnight_and_no_favorable_target_improvement():
    timed, _ = replay("daycap", [friday()], p=r.PP)
    assert timed["through"] == "2025-12-12" and timed["reason"] == "day" and not timed["carry"]
    gap, _ = replay("protect", [friday(), [(1260, 25, 30, 24, 26)]], p=r.PP)
    assert gap["reason"] == "target" and sum(map(sum, gap["marks"])) == 20 * 500
    protected, _ = replay("protect", [[(630, 0, 14, -1, 12)], [(1260, -2, 1, -4, 0)]], p=r.PP)
    assert protected["reason"] == "stop" and protected["gap"] and sum(map(sum, protected["marks"])) == -2 * 500


def test_oi_and_week_filters_are_direction_specific():
    z = dict(oi=1, week=-1, active=1)
    assert r.requirements(r.PP, "P3O", z) and not r.requirements(r.PP, "P5O", z)
    assert r.requirements(r.PP, "P3V", z) and not r.requirements(r.PP, "P3W", z)
    assert r.requirements(r.PP, "PL5", z) and r.requirements(r.PP, "P35", z)
