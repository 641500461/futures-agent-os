from datetime import datetime, timedelta
from decimal import Decimal as D
import pytest
from coverage_check import pressure, pick, mark, curve, checked_quote, group_id, summarize
from observe import strategy_label, distribution, aggregate

NOW = datetime.fromisoformat("2026-12-15T10:00:00+08:00")
ECON = {
    "tick_size": "1",
    "multiplier": "10",
    "fees": {"open": {"basis": "CNY_PER_LOT", "value": "2.5"}, "close_today": {"basis": "CNY_PER_LOT", "value": "2.5"}},
}


def q(sec, b="100", a="101", size="1", **other):
    ts = (NOW + timedelta(seconds=sec)).isoformat()
    return dict(
        {
            "as_of": ts,
            "event_time": ts,
            "available_time": ts,
            "bid_price": b,
            "ask_price": a,
            "bid_size": size,
            "ask_size": size,
            "observation_sha256": str(sec),
        },
        **other,
    )


@pytest.mark.parametrize(
    "change,book,want",
    [
        ("1", "BUY_HEAVY", 1),
        ("-1", "SELL_HEAVY", -1),
        ("0", "SELL_HEAVY", 0),
        ("-2", "BUY_HEAVY", 0),
        ("3", "BALANCED", 0),
        (None, "BUY_HEAVY", 0),
        ("NaN", "BUY_HEAVY", 0),
    ],
)
def test_pressure(change, book, want):
    assert pressure(dict(midpoint_change_ticks=change, current_book_bias=book)) == want


@pytest.mark.parametrize("sec,ok", [(179, False), (180, True), (204, True), (255, True), (255.1, False)])
def test_clock(sec, ok):
    assert (pick([q(sec)], NOW, 180, NOW + timedelta(minutes=5), D("1")) is not None) == ok


def test_expiry_without_interpolation_or_lookahead():
    assert pick([q(300)], NOW, 240, NOW + timedelta(minutes=5), D("1")) is None
    assert pick([q(240)], NOW, 240, NOW + timedelta(seconds=240), D("1")) is None
    assert pick([q(183, event_time=q(179)["as_of"])], NOW, 180, NOW + timedelta(seconds=300), D("1")) is None
    assert pick([q(183, available_time=q(184)["as_of"])], NOW, 180, NOW + timedelta(seconds=300), D("1")) is None
    assert pick([q(201), q(192)], NOW, 180, NOW + timedelta(minutes=5), D("1")) == q(192)


@pytest.mark.parametrize(
    "over",
    [
        {"ask_price": "101.5"},
        {"bid_price": "103"},
        {"bid_size": "0"},
        {"ask_size": "0"},
        {"bid_price": "0"},
        {"bid_price": "NaN"},
        {"ask_price": "Inf"},
        {"event_time": q(-31)["as_of"]},
        {"available_time": q(1)["as_of"]},
        {"event_time": q(1)["as_of"]},
    ],
)
def test_bad_book(over):
    assert not checked_quote(q(0, **over), D("1"))


def test_sides_and_one_lot_stress():
    assert mark(q(0), q(600, "103", "105"), ECON, 1, 0) == D("15")
    assert mark(q(0), q(600, "103", "105"), ECON, 1, 1) == D("-5")
    assert mark(q(0), q(600, "95", "98"), ECON, -1, 0) == D("15")
    assert mark(q(0), q(600, "95", "98"), ECON, -1, 1) == D("-5")


def test_per_notional_fees_on_adverse_levels():
    e = dict(
        ECON,
        fees={
            "open": {"basis": "NOTIONAL_RATE", "value": "0.001"},
            "close_today": {"basis": "NOTIONAL_RATE", "value": "0.002"},
        },
    )
    assert mark(q(0), q(600, "107", "110"), e, 1, 1) == D("40") - D("1020") * D(".001") - D("1060") * D(".002")
    with pytest.raises(ValueError):
        mark(q(0), q(600), dict(ECON, fees={"open": {"basis": "OTHER", "value": "0"}}), 1, 0)


def test_separate_matching_and_phase():
    points = [q(130), q(185), q(250), q(608, "105", "106")]
    observed = curve(q(0), NOW, NOW + timedelta(seconds=700), ECON, points, 1)
    for d in ["0", "120", "180", "240"]:
        assert observed[d] == {"covered": True, "stressed": True}
    both = summarize([observed, dict(observed, **{"240": None})])
    assert both["eligible"] == 2 and both["common"]["180"]["n"] == 1 and both["by_delay"]["180"]["n"] == 2
    assert all(m is None for m in curve(q(0), NOW, NOW + timedelta(seconds=608), ECON, points, 1).values())


@pytest.mark.parametrize(
    "field", ["account_id", "instrument", "session", "trading_date", "decision_scope", "phase_start", "phase_end"]
)
def test_no_joins_across_phase(field):
    fixed = {
        k: "a"
        for k in ["account_id", "instrument", "session", "trading_date", "decision_scope", "phase_start", "phase_end"]
    }
    assert group_id(fixed) != group_id({**fixed, field: "b"})


def test_roles_are_not_submissions():
    row = {
        "roles": {
            "strategy": {"status": "DEFERRED", "failure": "ValueError", "validation": "STRATEGY_MAX_LOSS_INVALID"}
        },
        "trigger_origin": "SCHEDULE",
        "decision": "DEFER",
        "scan_at": NOW,
    }
    assert strategy_label(row) == "INVALID/STRATEGY_MAX_LOSS_INVALID"
    assert aggregate([row])["completed_proposals"] == 0
    row["roles"]["strategy"] = dict(status="COMPLETED", decision="CANDIDATE")
    a = aggregate([row])
    assert a["completed_proposals"] == 1 and a["ready"] == a["full_phase_entries"] == 0
    assert distribution([None, 220, 230, 250])["p50"] == 230 and distribution([]) == {"n": 0}


def test_short_critique_is_distinct_from_full_phase_verdict_and_reviewer_inputs():
    row = dict(
        trigger_origin="SCHEDULE",
        decision="DEFER",
        ready=True,
        scan_at=NOW,
        runtime_outcome="DEFER",
        runtime_reason="INDEPENDENT_FULL_REVIEW_BLOCKED",
        roles={
            "pre_trade_critic": dict(status="COMPLETED", decision="CANDIDATE", verdict="PASS"),
            "arch007:strategy_plan": dict(status="COMPLETED", decision="FULL_PLAN", full_contract="v1"),
            "arch007:pre_trade_critic": dict(
                status="COMPLETED",
                decision="DEFER",
                verdict="REJECT",
                full_contract="v1",
                owner_projection="AVAILABLE",
                window_projection="VALID_LATEST_WINDOW",
            ),
        },
    )
    a = aggregate([row])
    assert a["full_phase_entries"] == 1 and a["ready"] == 1
    assert a["by_role"]["pre_trade_critic"]["verdict"] == {"PASS": 1}
    full = a["by_role"]["arch007:pre_trade_critic"]
    assert full["verdict"] == {"REJECT": 1} and full["full_contract"] == {"v1": 1}
    assert full["owner_views"] == {"AVAILABLE": 1} and full["window_views"] == {"VALID_LATEST_WINDOW": 1}
    assert a["ready_runtime_reason"] == {"INDEPENDENT_FULL_REVIEW_BLOCKED": 1}
    assert a["by_role"]["arch007:strategy_plan"]["decision"] == {"FULL_PLAN": 1}


def test_deferred_output_must_not_count_as_completed_verdict():
    r = dict(
        trigger_origin="SYSTEM", roles={"arch007:risk": dict(status="DEFERRED", decision="FULL_PLAN", verdict="PASS")}
    )
    review = aggregate([r])["by_role"]["arch007:risk"]
    assert review["verdict"] == {} and review["decision"] == {}
