"""Reservations, chronology, selection, and accounting controls."""

from types import SimpleNamespace as N
import pytest
import solo_rules as r
from solo_book import view, operate, measured, stats, ORIGINAL, ONE, new_panel
from solo_eval import later, control, POOL, CONTROL, MODES
from solo_placement import obstruction, available, placement
from solo_windows import restarted, SIZE
from quality_book import operate as baseline
from comp_contribution import unchanged


@pytest.fixture(scope="module")
def legacy():
    t = new_panel(r.prior.build())
    t.legacy = tuple(t.signals)
    t.groups = {k: [s for s in t.signals if s.k == k] for k in r.CORE.values()}
    t.delayed = t.paths
    refs = r.read(r.prior.HERE / "evaluation.json.gz")["accounts"]
    return t, refs


@pytest.mark.parametrize("y", (2021, 2023, 2025))
@pytest.mark.parametrize("c", ("base", "stress", "combined"))
def test_controls(legacy, y, c):
    t, refs = legacy
    for k in (*CONTROL, POOL):
        w = view(t, [k]) if k != POOL else view(t, include=True)
        b = operate(w, c, y, mode=MODES[k], check=True)
        m = measured(b)
        control(t, refs, k, c, y, b, m)
        if k == POOL:
            assert m["hs"]["identical"] and m["hs"]["count"] > 0
            initial = baseline(t.original, ORIGINAL, c, y)
            assert unchanged(initial, b)["identical"]
            if y == 2021 and c in r.BOTH:
                assert m["hs"]["count"] == 17
        else:
            assert m["lots"] == m["trades"]


def test_reservation_clock_is_not_future_information():
    def slot(i, cut):
        return N(i=i, cut=cut)

    journal = [(slot(5, 660), 1, 1, 1, 1, 0), (slot(8, 600), 1, 1, 1, 0, 0)]
    book = N(orders=[N(signal=slot(1, 600), begin=1, end=4)])
    known = obstruction(book, journal)
    assert known == ({2, 3, 4}, {5: 660})
    proposed = [slot(2, 600), slot(4, 855), slot(5, 600), slot(5, 660), slot(5, 855), slot(8, 600)]
    passed, counts = available(proposed, *known, 0)
    assert passed == [proposed[2], proposed[5]]
    assert counts == {"earlier_or_equal": 2, "held": 2, "free": 2}


def test_late_qualification_uses_each_year():
    d = dict(
        annual={"2025": 1, "2026": 2},
        counts={"2025": 4, "2026": 2},
        ex1=2,
        safe=True,
        breach=0,
        margin_call=0,
        over_cap=0,
        incomplete=False,
        margin_days=0,
        cohort_over=0,
    )
    assert not later({c: d for c in r.BOTH})
    assert later(dict(base=d, stress=dict(d, annual={"2025": 0, "2026": 100}))) == ["profit"]
    assert later(dict(base=d, stress=dict(d, ex1=0, safe=False))) == ["without_best", "funding"]


def test_empty_set_never_replays_pool():
    assert placement(None, None, [], [], None) == dict(
        eligible=[], details={}, conclusions={}, passed=[], promotion_eligible=False
    )


def test_restarts_and_marks(legacy):
    t, _ = legacy
    w = view(t, ["FL"])
    for i in (0, 200, 500, len(r.DAYS) - SIZE):
        m, v, s = restarted(w, ONE, i)
        assert m["stress"] == s[1] and m["base"] == v[1] and v[3] in (0, 1)
        assert m["extra_tick_fixed"] <= m["stress"]


def test_prefix_does_not_settle_after_year_end(legacy):
    t, _ = legacy
    for k in CONTROL:
        w = view(t, [k])
        b = operate(w, "stress", 2021, last=2023, check=True)
        z = stats(b)
        assert b.days[-1] == r.DAYS[r.FIRST[2024] - 1] and set(z["annual"]) == {"2021", "2022", "2023"}
        assert all(o.end < len(b.days) for o in b.orders)


def test_prefix_includes_only_known_controls():
    assert "HS" not in CONTROL and len(r.SPECS) == 30 and not set(r.SPECS) & set(CONTROL)
