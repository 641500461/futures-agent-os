"""The analogue decision takes only prior bar features, central risk terms and embargoed earlier weeks."""

from __future__ import annotations
from datetime import date, timedelta
import pytest
from analog_lock import Offer, Seen, inputs, opportunities, choose, eligible, nearest
from test_weekly import P, KEY


def test_asof_direction_vector_excludes_outcomes():
    state = dict(m1=1, m5=-1, q15=0, hour=1, d20=-1, weekly=1, rel=1.05, oi=0)
    point = inputs(state, -1)
    assert point == (-1, 1, 0, -1, 1, -1, -1, 1, 0)

    class Proposal(dict):
        def __getitem__(self, key):
            assert key != "paths"
            return super().__getitem__(key)

    day = "2023-01-03"
    first = "DCE.pp2305"
    item = Proposal(side=-1, risk=50000, reserve=700000, micro=[-1, 1], months=[first])
    row = {"day": day, "events": {P: {KEY: item}}}
    features = {(day, first): state}
    assert opportunities(row, features, P, {KEY}) == [Offer(KEY, 50000, point)]
    assert not opportunities(row, {(day, "DCE.pp2301"): state}, P, {KEY})
    item["risk"] = 100001
    assert not opportunities(row, features, P, {KEY})


def test_embargo_counts_sessions_not_days_and_excludes_entire_target_week():
    weeks = [(2022, x) for x in range(42, 53)] + [(2022, 52)] * 4 + [(2023, 1)] * 3
    assert eligible(weeks, 15) == 3
    with pytest.raises(ValueError, match="WEEK_CUTOFF"):
        eligible(weeks, 16)


def examples():
    start = date(2021, 4, 5)
    return [Seen((start + timedelta(weeks=i)).isoformat(), (2021, 14 + i), (1, 0), 0.02) for i in range(13)]


def test_nearest_uses_twelve_distinct_weeks_and_recent_ties():
    old = examples()
    extra = Seen("2021-06-29", old[-1].week, (1, 0), 1)
    assert not nearest([*old[:10], old[-1], extra], (1, 0))
    picked = nearest([*old, extra], (1, 0))
    assert len({s.week for s in picked}) == 12 and picked[0] == extra and old[0] not in picked
    assert nearest([*old, extra._replace(coords=(0, 0))], (1, 0))[0] == old[-1]


def test_no_optimization_or_fallback_after_failed_forecast():
    known = examples()
    second = [s._replace(value=-0.01) for s in known]
    second[-1] = second[-1]._replace(value=2.0)
    options = [Offer("a", 2000, (1, 0)), Offer("b", 1000, (1, 0)), Offer("c", 500, (1, 0))]
    rec = choose(options, {"a": known, "b": second, "c": known[:11]})
    assert rec["selected"] == "a" and rec["reference"] == "b"
    assert rec["scores"] == {"a": 0.02, "b": -0.01}
    assert choose(options, {"a": second})["selected"] is None
    assert choose(options, {"a": known, "b": known})["selected"] == "b"
