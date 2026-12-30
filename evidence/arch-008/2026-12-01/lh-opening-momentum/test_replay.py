from decimal import Decimal as D
from types import SimpleNamespace
import json
import replay as m


def bar(o=10000, h=10000, low=10000, c=10000):
    return SimpleNamespace(open=o, high=h, low=low, close=c)


def bars():
    from datetime import timedelta

    b = {}
    t = m.timestamp("2026-11-23", "09:00")
    while t < m.timestamp("2026-11-23", "15:00"):
        b[t.strftime("%H:%M")] = bar()
        t += timedelta(minutes=1)
    b["09:29"] = bar(c=10005)
    return b


def test_risk_stop_maximal_tick_distance_both_sides():
    for price in (9500, 10000, 12000):
        for side in (-1, 1):
            for penalty in (D(5), D(10)):
                stop, risk, n = m.risk_stop(D(price), side, penalty)
                assert stop % 5 == 0 and 0 < risk <= 1000
                farther = stop - side * 5
                assert -m.net(D(price), farther - side * penalty, side) > 1000


def test_signal_only_opening_thirty_minutes():
    b = bars()
    expected = m.direction(b)
    for clock in b:
        if clock not in ("09:00", "09:29"):
            b[clock] = bar(c=5000)
    assert m.direction(b) == expected == 1
    b["09:29"] = bar(c=10000)
    assert m.direction(b) == 0
    b["09:29"] = bar(c=9995)
    assert m.direction(b) == -1


def test_minute_time_exit_ignores_1459_future_high_low_close():
    b = bars()
    r = m.minute_trade("2026-11-23", b, "14:31", "momentum")
    b["14:59"] = bar(o=10000, h=20000, low=1, c=1)
    assert m.minute_trade("2026-11-23", b, "14:31", "momentum") == r
    assert r["reason"] == "TIME"


def test_minute_stop_and_adverse_gap():
    b = bars()
    b["14:32"] = bar(o=9800, h=9800, low=9700, c=9750)
    r = m.minute_trade("2026-11-23", b, "14:31", "momentum")
    assert r["reason"] == "STOP" and r["exit"] == 9790 and r["net"] < -1000


def test_minute_last_open_stop_gap_before_time():
    b = bars()
    b["14:59"] = bar(o=9800, h=12000, low=1, c=10000)
    r = m.minute_trade("2026-11-23", b, "14:31", "momentum")
    assert r["reason"] == "STOP_GAP_AT_TIME"


def quote(clock, bid, ask, seq=1):
    return (
        m.ns(m.timestamp("2026-11-23", clock)),
        None if bid is None else D(bid),
        None if ask is None else D(ask),
        seq,
    )


def test_tick_short_cannot_exit_without_ask_and_no_fake_last_price():
    qs = [quote("14:35:01", 10000, 10005), quote("14:59:00", 10060, None, 2)]
    r = m.tick_trade("2026-11-23", bars(), qs, "14:35", "always_short")
    assert r["status"] == "UNRESOLVED" and r["exit"] is None and r["unavailable_exit_quotes"] == 1


def test_tick_long_can_exit_bid_only_quote():
    qs = [quote("14:35:01", 10000, 10005), quote("14:59:00", 10060, None, 2)]
    r = m.tick_trade("2026-11-23", bars(), qs, "14:35", "always_long")
    assert r["status"] == "CLOSED" and r["exit"] == 10055 and r["reason"] == "TIME"


def test_tick_stop_has_priority_at_time_and_actual_quote_price():
    qs = [quote("14:35:01", 10000, 10005), quote("14:59:00", 9800, None, 2)]
    r = m.tick_trade("2026-11-23", bars(), qs, "14:35", "always_long")
    assert r["reason"] == "STOP" and r["exit"] == 9795


def test_tick_entry_delay_and_deadline():
    early = quote("14:35:00", 10000, 10005)
    late = quote("14:35:31", 10000, 10005, 2)
    assert m.tick_trade("2026-11-23", bars(), [early, late], "14:35", "momentum")["status"] == "ENTRY_UNAVAILABLE"


def test_tick_quotes_after_phase_end_cannot_exit():
    qs = [quote("14:35:01", 10000, 10005), quote("15:00:00", 10060, 10065, 2)]
    assert m.tick_trade("2026-11-23", bars(), qs, "14:35", "momentum")["status"] == "UNRESOLVED"


def test_nonfinite_and_zero_size_not_priced():
    assert m.maybe_price({"p": "nan", "q": "1"}, "p", "q") is None
    assert m.maybe_price({"p": "10000", "q": "0"}, "p", "q") is None
    assert m.maybe_price({"p": "10000", "q": "5"}, "p", "q") == 10000


def test_frozen_results_no_escalation_and_initial_loss_bound():
    p = json.loads((m.HERE / "result.json").read_text())
    assert p["qualifies_only_for_new_forward_study"] is False
    assert p["activation_allowed"] is False
    for arm in p["arms"].values():
        halted = False
        for row in arm["rows"]:
            if halted:
                assert row["status"] == "HALTED_AFTER_UNRESOLVED"
            if row["status"] == "UNRESOLVED":
                halted = True
            if "modelled_initial_loss" in row:
                assert 0 < D(row["modelled_initial_loss"]) <= 1000
