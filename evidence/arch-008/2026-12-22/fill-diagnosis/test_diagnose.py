from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest
from diagnose import classify, paired, scenario, profile, in_band

T = datetime.fromisoformat("2026-12-16T09:30:00+08:00")
ECON = {
    "tick_size": "1",
    "multiplier": "10",
    "fees": {"open": {"basis": "CNY_PER_LOT", "value": "2"}, "close_today": {"basis": "CNY_PER_LOT", "value": "3"}},
}


def test_dispositions_do_not_merge_reasons():
    base = dict(
        scan=dict(failure_code="ValueError"),
        roles={
            "strategy": dict(status="COMPLETED", decision="DEFER"),
            "main_synthesize": dict(status="DEFERRED", failure_code="LocalProviderDeadlineExceeded"),
        },
    )
    assert classify(base) == "STRATEGY_DEFER"
    assert (
        classify(
            dict(base, roles={"main_select": dict(status="DEFERRED", failure_code="LocalProviderDeadlineExceeded")})
        )
        == "MAIN_TIMEOUT"
    )
    assert (
        classify(
            dict(base, roles={"strategy": dict(status="DEFERRED", failure_code="ValueError", decision="CANDIDATE")})
        )
        == "STRATEGY_INVALID"
    )
    assert classify(dict(base, roles={}, scan={"failure_code": "EXPIRED_OR_NO_SOURCE"})) == "EXPIRED_OR_NO_SOURCE"
    assert (
        classify(
            dict(
                base,
                roles={
                    "strategy": dict(status="COMPLETED", decision="CANDIDATE"),
                    "pre_trade_critic": dict(status="COMPLETED", verdict="DEFER"),
                },
            )
        )
        == "CRITIC_DEFER"
    )


@pytest.mark.parametrize(
    "side,entry,exit_,value", [(1, 100, 104, 15), (-1, 104, 100, 15), (1, 100, 98, -45), (-1, 100, 102, -45)]
)
def test_stress_uses_both_fees_and_direction(side, entry, exit_, value):
    assert scenario(ECON, side, D(entry), D(exit_), 1) == value


def book(sec, bid, ask):
    at = (T + timedelta(seconds=sec)).isoformat()
    return dict(
        event_time=at,
        available_time=at,
        as_of=at,
        bid_price=str(bid),
        ask_price=str(ask),
        bid_size="1",
        ask_size="2",
        observation_sha256=str(sec),
    )


def test_reversed_side_uses_identical_instrument_time_window_and_visible_depth():
    q = [book(179, 1, 2), book(180, 100, 101), book(183, 150, 151), book(608, 105, 106)]
    assert paired(q, T, T + timedelta(minutes=20), ECON, 1) == (True, True, False, False)
    assert paired(q, T, T + timedelta(minutes=20), ECON, -1) == (False, False, True, True)
    assert paired(q, T, T + timedelta(seconds=608), ECON, 1) is None
    q[-1]["bid_size"] = "0"
    assert paired(q, T, T + timedelta(minutes=20), ECON, 1) is None
    assert paired([book(256, 1, 2), book(608, 5, 6)], T, T + timedelta(minutes=20), ECON, 1) is None


def test_band_has_directional_side_and_exclusive_expiry():
    s = dict(
        direction="LONG", entry_lower="100", entry_upper="104", expires_at=(T + timedelta(seconds=300)).isoformat()
    )
    assert in_band(s, book(90, 99, 100), T + timedelta(seconds=89)) is True
    assert in_band(dict(s, direction="SHORT"), book(90, 99, 100), T) is False
    assert in_band(s, book(100, 100, 101), T + timedelta(seconds=100)) is None
    assert in_band(s, book(300, 100, 101), T) is None
    assert in_band(s, dict(book(100, 100, 101), event_time=T.isoformat()), T) is None


def test_profile_only_counts_summary_terms_once():
    assert profile(["rounded rounded stop, per-lot loss", "flat spread"]) == {
        "rounded": 1,
        "protection": 1,
        "cost": 1,
        "loss": 1,
        "cost_and_protection": 0,
    }


def test_both_series_must_be_fresh_at_the_new_time_without_borrowing_future_bars():
    from bar_timing import fresh_pair

    def row(duration, lag):
        return {
            "end": (T - timedelta(seconds=lag)).isoformat(),
            "start": (T - timedelta(seconds=lag + duration)).isoformat(),
        }

    one = [row(60, 120)]
    five = [row(300, i * 300 + 360) for i in reversed(range(5))]
    assert fresh_pair(T, one, five)
    assert not fresh_pair(T + timedelta(microseconds=1), one, five)
    assert not fresh_pair(T, one, five[:4])
    assert not fresh_pair(T, [row(60, -1)], five)
    assert not fresh_pair(T, one, [row(300, 1860), *five[1:]])


def test_schedule_keeps_trigger_kinds_separate():
    from diagnose import schedule

    runs = [dict(symbol="DCE.LH2701", slot=T.isoformat(), origin=k) for k in ("SCHEDULE", "SYSTEM", "ACCOUNT")]
    actual = schedule(runs, T.isoformat(), (T + timedelta(minutes=10)).isoformat())
    assert actual["periods"]["all"] == dict(slots=10, observed=1, missing_as_of_cutoff=9, duplicate=0)
    assert actual["other_records"] == 2


def test_skip_input_failures_even_if_workflow_reports_no_trade():
    r = {"scan": {"decision": "NO_TRADE", "deterministic_entry": {"input_failure": "STALE_COMPLETED_BAR"}}, "roles": {}}
    assert classify(r) == "STALE_COMPLETED_BAR"
    r["scan"]["deterministic_entry"]["input_failure"] = None
    assert classify(r) == "RULE_NO_CANDIDATE"
