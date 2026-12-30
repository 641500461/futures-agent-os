"""Synthetic no-provider tests; no observed outcome selection."""

from copy import deepcopy
from decimal import Decimal as D
import exit_audit as m


def quote(sec, ident, bid=100, ask=101, valid=True):
    return dict(at=sec * m.SECOND, id=ident, bid=D(bid), ask=D(ask), valid=valid)


def fixture(end=1000):
    params = dict(
        tick_size="1",
        multiplier="1",
        fees={
            "open": dict(basis="NOTIONAL_RATE", value="0.001"),
            "close_today": dict(basis="NOTIONAL_RATE", value="0.002"),
        },
    )
    snap = dict(
        snapshot_at=m.path.iso(0),
        phase_start=m.path.iso(0),
        phase_end=m.path.iso(end * m.SECOND),
        proposal_reference_inputs=dict(governed_simulation=dict(rule_binding=dict(parameters=params))),
    )
    setup = dict(
        direction="LONG",
        stop="90",
        target="120",
        risk_cap_cny="100",
        trigger="100",
        maximum_entry_price="101",
        observed_bid="99",
        observed_ask="100",
        expires_at=m.path.iso(300 * m.SECOND),
    )
    event = dict(event_ns=m.SECOND, bid="100", ask="101")
    return setup, snap, event


def test_stop_has_priority_over_time_and_uses_original_fees_and_one_tick_per_leg():
    setup, snap, event = fixture()
    stream = [quote(i, i) for i in range(602)]
    stream[-1] = quote(601, 601, 90, 91)
    result = m.exit_path(stream, setup, snap, event)
    assert result["exit_kind"] == "STOP"
    # entry102, exit89, open fee .102 and close fee .178.
    assert D(result["stressed_net_cny"]) == D("-13.280")


def test_target_and_short_direction_executable_side():
    setup, snap, event = fixture()
    setup.update(direction="SHORT", stop="110", target="80")
    result = m.exit_path([quote(0, 0), quote(1, 1), quote(2, 2, 79, 80)], setup, snap, event)
    assert result["exit_kind"] == "TARGET" and result["displayed_entry"] == "100" and result["displayed_exit"] == "80"


def test_missing_id_gap_invalid_or_offgrid_before_exit_is_unresolved():
    setup, snap, event = fixture()
    for stream in (
        [quote(0, 0), quote(1, 1), quote(7, 2, 120, 121)],
        [quote(0, 0), quote(1, 1), quote(2, 3, 120, 121)],
        [quote(0, 0), quote(1, 1), quote(2, 2, 120, 121, False)],
        [quote(0, 0), quote(1, 1), quote(2, 2, "120.5", 121)],
    ):
        assert m.exit_path(stream, setup, snap, event)["status"] == "UNRESOLVED"


def test_session_close_is_retrospective_mark_requires_right_coverage():
    setup, snap, event = fixture(10)
    stream = [quote(i, i) for i in range(11)]
    result = m.exit_path(stream, setup, snap, event)
    assert result["status"] == "RESOLVED_RETROSPECTIVE_CLOSE_MARK" and result["exit_at"] == m.path.iso(9 * m.SECOND)
    assert m.exit_path(stream[:-1], setup, snap, event)["status"] == "UNRESOLVED"


def test_stop_risk_cap_is_recomputed_at_actual_entry():
    setup, snap, event = fixture()
    setup["risk_cap_cny"] = "1"
    assert m.exit_path([quote(0, 0), quote(1, 1)], setup, snap, event)["status"] == "INITIAL_STOP_RISK_REJECTED"


def test_trigger_prefix_gap_is_unresolved_not_no_entry_or_restarted_watch():
    setup, snap, event = fixture()
    setup.update(trigger="105", maximum_entry_price="106")
    result = m.witnessed([quote(0, 0), quote(6, 1, 105, 106)], setup, snap, 6 * m.SECOND)
    assert result["status"] == "INCONCLUSIVE" and "QUOTE_GAP_OVER_FIVE_SECONDS" in result["reason"]


def test_time_exit_uses_first_eligible_quote_and_original_target_is_unchanged():
    setup, snap, event = fixture()
    stream = [quote(i, i) for i in range(602)]
    original = deepcopy(setup)
    result = m.exit_path(stream, setup, snap, event)
    assert result["exit_kind"] == "TEN_MINUTE_TIME_EXIT" and result["exit_at"] == m.path.iso(601 * m.SECOND)
    assert setup == original


def test_sparse_sensitivity_requires_local_three_quote_trigger_and_keeps_ids():
    setup, snap, event = fixture()
    event.update(event_ns=12 * m.SECOND, tick_id=3)
    stream = [quote(0, 0), quote(10, 1), quote(11, 2), quote(12, 3), quote(40, 4, 120, 121)]
    assert m.exit_path(stream, setup, snap, event)["status"] == "UNRESOLVED"
    assert m.exit_path(stream, setup, snap, event, strict=False)["exit_kind"] == "TARGET"
    for bad in (
        [stream[0], quote(1, 1), stream[2], stream[3], stream[4]],
        [stream[0], stream[1], quote(11, 8), stream[3], stream[4]],
    ):
        assert m.exit_path(bad, setup, snap, event, strict=False)["status"] == "UNRESOLVED"


def test_same_event_timestamp_retains_provider_id_order_after_entry():
    setup, snap, event = fixture()
    event["tick_id"] = 1
    stream = [quote(0, 0), quote(1, 1), quote(1, 2, 90, 91)]
    assert m.exit_path(stream, setup, snap, event)["exit_kind"] == "STOP"


def test_trigger_triple_strictly_increasing_even_when_full_path_keeps_equal_times():
    setup, snap, event = fixture()
    event.update(event_ns=2 * m.SECOND, tick_id=3)
    stream = [quote(0, 0), quote(1, 1), quote(1, 2), quote(2, 3), quote(3, 4, 120, 121)]
    assert m.exit_path(stream, setup, snap, event, strict=False)["status"] == "UNRESOLVED"
    assert m.exit_path(stream, setup, snap, event)["exit_kind"] == "TARGET"


def test_entry_exactly_at_exclusive_phase_end_is_never_admitted():
    setup, snap, event = fixture(10)
    event.update(event_ns=10 * m.SECOND, tick_id=10)
    for strict in (True, False):
        result = m.exit_path([quote(i, i) for i in range(11)], setup, snap, event, strict=strict)
        assert result["status"] == "NO_ENTRY" and result["reason"] == "ENTRY_OUTSIDE_EXCLUSIVE_CONTINUOUS_SESSION"
