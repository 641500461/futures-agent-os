from datetime import datetime, timedelta, UTC
import json

import pytest

from intervals import Leg
from pack import compress_rows, unpack, evaluate
from replay import trials
from screening import chronology, pool
from selection import bootstrap, holdout_checks, quality, review, training_key, validation_key, top_groups, final_stage
from signals import BOOK, PRODUCTS, snapshots


def health():
    return dict(days=359, full_days=359, daily_context=359, irregular_nights=0, broken_links=0)


def metrics():
    base = dict(
        valid=True,
        net=10000,
        trades=40,
        days=359,
        intervals=154,
        annual={"2025": 7000, "2026": 3000},
        half={"a": 4, "b": 3, "c": 2},
        quarter={i: 1 for i in range(6)},
        half_trades={"a": 12, "b": 12, "c": 16},
        best=2400,
        trimmed=5000,
        thin_adjusted=9000,
        score=3.5,
        issues={},
    )
    return {
        k: {**base, "net": -1000 if k == "opposite" else 10000}
        for k in ["base", "double", "stress", "combined", "later", "opposite"]
    }


def test_source_coverage_required():
    assert quality(health())
    for k in ("full_days", "daily_context"):
        assert not quality({**health(), k: 200})
    assert not quality({**health(), "broken_links": 1})
    assert not quality({**health(), "irregular_nights": 4})


def test_bootstrap_preserves_all_days_and_partial_block():
    for n in (20, 30, 359):
        r = bootstrap([6] * n, "DCE.i", 20, draws=1001)
        assert r["low"] == 6 * n and not r["nonpositive"]
        assert bootstrap([-2] * n, "DCE.i", 10, 321)["low95"] == -2 * n
        a = [(-1 if i % 2 else 1) * i for i in range(n)]
        assert bootstrap(a, "DCE.i", 10, 1000) == bootstrap(a, "DCE.i", 10, 1000)


def test_development_fallback_label_never_promotes_weak_rule():
    r = metrics()
    a = review("opening", r, True)
    r["double"]["net"] = -2
    b = review("snap", r, True)
    assert not b["pass_screen"] and a["pass_screen"]
    assert training_key(a) > training_key(b)
    assert validation_key(a, a) > validation_key(b, a)
    assert validation_key(b, a) < validation_key(a, a)
    r["base"]["issues"] = {"partial_source": 1}
    assert not review("opening", r, False)["complete"]
    profiles = {code: review(code, metrics(), True) for code in ("on_week", "trend", "opening")}
    assert set(top_groups(profiles)) == {"intraday", "overnight", "swing"}


def test_no_waiver_if_six_months_weak_or_one_tail_or_friction():
    m = metrics()
    bounds = [dict(low=1), dict(low=200)]
    assert all(holdout_checks("opening", m, bounds, True, health()).values())
    assert not all(holdout_checks("opening", m, bounds, False, health()).values())
    for k in ["base", "double", "later", "stress", "combined"]:
        r = metrics()
        r[k]["net"] = 0
        assert not all(holdout_checks("opening", r, bounds, True, health()).values())
    m["base"]["half"]["c"] = -1
    m["base"]["trimmed"] = -5
    flags = holdout_checks("opening", m, [dict(low=-1), dict(low=1)], True, health())
    assert not flags["best_days"] and not flags["all_halves"] and not flags["simultaneous_lower"]
    assert not holdout_checks("opening", metrics(), [], True, health())["simultaneous_lower"]


def test_frozen_only_and_chronology():
    leaders = dict(intraday={"code": "gap"}, overnight={"code": "on_week"}, swing={"code": "slow"})
    items = {p: dict(leaders=leaders, choice="slow") for p in PRODUCTS}
    assert pool("check", {"items": items})["DCE.m"] == ["gap", "on_week", "slow"]
    assert pool("test", {"items": items})["DCE.m"] == ["slow"]
    with pytest.raises(ValueError, match="RESELECTION"):
        final_stage("DCE.m", {"signals": ["slow", "on_week"]}, items["DCE.m"])
    now = datetime.now(UTC)
    run = dict(first="2025-01-02", last="2025-01-03", finished=now.isoformat(), wall=50)
    src = {"collection": {"runs": [run]}}

    def age(n):
        return (now - timedelta(seconds=n)).isoformat()

    chronology("test", src, {"at": age(51), "stage": "check"})
    with pytest.raises(ValueError, match="NOT_FROZEN"):
        chronology("test", src, {"at": age(49), "stage": "check"})
    with pytest.raises(ValueError, match="DATE_RANGE"):
        chronology("check", src, {"at": age(80), "stage": "fit"})


def test_tape_replay_equals_direct_and_omits_source_values():
    p = "SHFE.cu"
    codes = ["opening", "on_week", "trend"]
    x = {k: 0.1 for k in ("run", "gap", "since", "m1", "m5", "upper", "lower")}
    x.update(up5=2, down5=1, m15=0.4, close15=0.7)
    higher = {k: 1 for k in ("d1", "d3", "d5", "d20", "mid", "week")}
    leg = Leg(2000, 300, 300, 500, 500, 300, 500, 200, 200, 0, 0, 0, 0, -200, 5000, 0)
    link = dict(contract="SHFE.cu2605", SW=[leg] * 4, ON=[leg] * 4, days_hash="prefix", audit="old-hash", n=480)
    rows = {
        f"2026-01-0{i}": dict(
            contract="SHFE.cu2605",
            day=[75, 60, 90],
            night=240,
            n=465,
            step=1000,
            audit="bar-hash",
            x={"open": x, "late": x},
            higher=higher,
            days_hash="prefix",
            moves={"A": [leg._replace(early=1)] * 4},
            from_prior=link,
        )
        for i in (1, 2, 3, 4)
    }
    snaps = snapshots({p: rows})[p]
    record = compress_rows(p, rows, snaps, codes)
    payload = json.dumps(record)
    assert all(k not in payload for k in ("higher", "bar-hash", "m15", "close15", "days_hash"))
    data = unpack(p, json.loads(payload))
    for code in codes:
        assert evaluate(p, data, code, True) == trials(p, BOOK[code], rows, snaps, True)
    truncated = unpack(p, record, "2026-01-02", "2026-01-03")
    assert evaluate(p, truncated, "trend")[1]["base"].metrics["intervals"] == 1
    assert evaluate(p, truncated, "trend")[1]["base"].metrics["trades"] == 1


def test_unusual_night_schedules():
    from pack import expected_night

    assert expected_night("DCE.lh", "2025-10-15", "2025-10-14") == 0
    assert expected_night("DCE.i", "2019-03-29", "2019-03-28") == 150
    assert expected_night("DCE.c", "2019-03-29", "2019-03-28") == 0
    assert expected_night("DCE.c", "2019-04-01", "2019-03-29") == 120
    assert expected_night("SHFE.au", "2019-12-26", "2019-12-25") == 240
    assert expected_night("CZCE.CF", "2019-12-26", "2019-12-25") == 30
    assert expected_night("SHFE.au", "2020-03-12", "2020-03-11") == 0
    assert expected_night("SHFE.au", "2020-05-07", "2020-05-06") == 330
    assert expected_night("SHFE.cu", "2025-10-09", "2025-09-30") == 0
