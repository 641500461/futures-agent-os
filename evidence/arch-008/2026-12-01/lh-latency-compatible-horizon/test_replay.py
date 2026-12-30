from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace
import hashlib
import json
import copy
import numpy as np
import replay as h


def row():
    start = datetime(2026, 9, 23, 1, tzinfo=timezone.utc)
    p = [
        SimpleNamespace(start=start + timedelta(minutes=i), open=10000, high=10005, low=9995, close=10000)
        for i in range(75)
    ]
    return dict(day="2026-09-23", phase=p, index=20, decision_at=p[20].start.isoformat(), features=[0.0] * 6)


def test_common_universe_excludes_full_thirty_minute_unavailable_for_both():
    r = row()
    days = {r["day"]: [r["phase"]]}
    vol = {b.start: D(1) for b in r["phase"]}
    rows = h.universe(days, vol)
    assert [a["index"] for a in rows] == [20, 30, 40]
    assert all(a["index"] + 33 < len(a["phase"]) for a in rows)


def test_wait_stop_touch_then_recover_voids_both_horizons():
    r = row()
    r["phase"][21].low = 9985
    for hold in (10, 30):
        t = h.simulate(r, 1, hold)
        assert t["status"] == "WAIT_STOP_INVALIDATED" and t["net"] == 0 and t["entry"] is None


def test_wait_stop_short_equality_invalidates_baseline_and_stress():
    r = row()
    r["phase"][22].high = 10010
    for hold in (10, 30):
        for ex in (0, 1):
            assert h.simulate(r, -1, hold, ex)["status"] == "WAIT_STOP_INVALIDATED"


def test_features_do_not_include_wait_or_exit_data():
    r = row()
    volume = [D(1)] * 75
    expected = h.m.features(r["phase"], volume, 20)
    for b in r["phase"][20:]:
        b.close = 19000
        b.low = 1
        b.high = 20000
    assert h.m.features(r["phase"], volume, 20) == expected


def test_horizon_exit_exact_open_without_future_high_low_close():
    for hold in (10, 30):
        r = row()
        a = h.simulate(r, 1, hold)
        last = 23 + hold
        r["phase"][last].low = 1
        r["phase"][last].high = 20000
        r["phase"][last].close = 1
        assert h.simulate(r, 1, hold) == a and a["reason"] == "TIME"
        assert a["exit_at"] == r["phase"][last].start.isoformat()


def test_stop_is_identical_and_horizon_changes_only_future_exit_path():
    r = row()
    r["phase"][40].low = 9980
    a = h.simulate(r, 1, 10)
    b = h.simulate(r, 1, 30)
    assert a["stop"] == b["stop"] and a["entry"] == b["entry"]
    assert a["reason"] == "TIME" and b["reason"] == "STOP"


def test_risk_and_gap_do_not_move_stop():
    r = row()
    r["phase"][23].open = 10100
    t = h.simulate(r, 1, 30)
    assert t["status"] == "DELAYED_ENTRY_RISK_REJECTED" and t["stop"] == 9990
    r = row()
    r["phase"][24].open = 9800
    r["phase"][24].low = 9700
    t = h.simulate(r, 1, 30)
    assert t["initial_modelled_loss"] <= 1000 and t["net"] < -1000


def test_daily_one_open_even_if_first_loses():
    a = row()
    b = copy.deepcopy(a)
    b["index"] = 40
    b["decision_at"] = b["phase"][40].start.isoformat()
    out = h.evaluate([a, b], [[1, -1], [1, -1]], 30)
    assert out["rows"][0]["status"] == "CLOSED" and out["rows"][1]["status"] == "DAILY_RESEARCH_OPEN_CAP"


def test_wait_invalidation_does_not_consume_actual_open_cap():
    a = row()
    a["phase"][21].low = 9985
    b = row()
    b["index"] = 40
    b["decision_at"] = b["phase"][40].start.isoformat()
    out = h.evaluate([a, b], [[1, -1], [1, -1]], 30)
    assert out["rows"][0]["status"] == "WAIT_STOP_INVALIDATED" and out["rows"][1]["status"] == "CLOSED"


def quote(r, index, bid, ask, seq=1):
    return (h.f.nano(r["phase"][index].start), None if bid is None else D(bid), None if ask is None else D(ask), seq)


def test_conditional_tick_wait_unknown_or_crossed_rejects():
    r = row()
    qs = [quote(r, 20, 10000, None), quote(r, 23, 10000, 10005, 2)]
    assert h.tick_trade(r, qs, -1, 30, 0)["status"] == "WAIT_REVALIDATION_UNAVAILABLE"
    qs = [quote(r, 20, 9985, 9990), quote(r, 23, 10000, 10005, 2)]
    assert h.tick_trade(r, qs, 1, 30, 0)["status"] == "WAIT_STOP_INVALIDATED"


def test_conditional_tick_missing_exit_no_fake_fill():
    r = row()
    qs = [quote(r, 20, 10000, 10005), quote(r, 23, 10000, 10005, 2), quote(r, 53, 10060, None, 3)]
    t = h.tick_trade(r, qs, -1, 30, 0)
    assert t["status"] == "UNRESOLVED" and t["exit"] is None and t["missing_liquidations"] == 1


def test_compact_and_full_output_private_and_model_reproducible():
    path = h.ROOT / "lh-horizon-full-result.json"
    full = json.loads(path.read_text())
    p = json.loads((h.HERE / "result.json").read_text())
    assert (
        "training" not in p and p["local_only_full_result"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    )
    a, b = full["training"]["10"], full["training"]["30"]
    assert [(r["decision_at"], r["features"]) for r in a] == [(r["decision_at"], r["features"]) for r in b]
    for name, rows in full["training"].items():
        x = np.array([r["features"] for r in rows])
        y = np.array([[float(r["long"]["net"]), float(r["short"]["net"])] for r in rows])
        assert h.m.fit(x, y) == full["models"][name]
        assert max(r["day"] for r in rows) < min(full["periods"]["first"])
        assert p["training_sha256"][name] == h.fingerprint(rows)
    for key, arm in p["minute"].items():
        assert "rows" not in arm and arm["outcome_path_sha256"] == h.fingerprint(full["minute"][key]["rows"])
    assert full["training_slots"] == 648 and full["evaluation_slots"] == 352
    assert full["contenders_for_L1"] == [] and full["L1_validation_status"] == "NOT_REACHED_NO_MINUTE_CONTENDER"


def test_no_actual_l1_source_requested_if_gate_not_met(monkeypatch):
    monkeypatch.setattr(h.f, "tick_source", lambda _: (_ for _ in ()).throw(AssertionError("L1notreached")))
    p = h.audit()
    assert p["tick"] == {} and p["tick_coverage"] is None and not p["activation_allowed"]
