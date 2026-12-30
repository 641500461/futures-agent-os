import copy
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace
import numpy as np
import replay as m


def row():
    start = datetime(2026, 9, 23, 1, tzinfo=timezone.utc)
    phase = [
        SimpleNamespace(start=start + timedelta(minutes=i), open=10000, high=10005, low=9995, close=10000)
        for i in range(75)
    ]
    return dict(day="2026-09-23", phase=phase, index=20, decision_at=phase[20].start.isoformat(), features=[0.0] * 6)


def test_features_ignore_current_and_future_bars_and_volume():
    r = row()
    v = [D(1)] * 75
    a = m.features(r["phase"], v, 20)
    for i in range(20, 75):
        r["phase"][i].high = 20000
        r["phase"][i].close = 19000
        v[i] = D(99999)
    assert m.features(r["phase"], v, 20) == a


def test_features_have_exact_fifteen_bar_window():
    r = row()
    v = [D(1)] * 75
    a = m.features(r["phase"], v, 20)
    for i in range(5):
        r["phase"][i].close = 5000
        v[i] = D(999)
    assert m.features(r["phase"], v, 20) == a
    assert m.features(r["phase"], [D(0)] * 75, 20)[-1] == 0


def test_fit_uses_only_passed_training_data_and_intercept_unpenalized():
    x = np.arange(60, dtype=float).reshape(10, 6)
    y = np.tile([-300.0, -250.0], (10, 1))
    a = m.fit(x, y)
    later = np.ones((3, 6)) * 99999
    m.predict(a, later)
    assert a == m.fit(x, y)
    assert np.allclose(a["intercept"], [-300.0, -250.0])
    assert np.allclose(a["slopes"], 0)


def test_exact_ridge_normal_equation_and_training_only_scaler():
    rng = np.random.default_rng(4)
    x = rng.normal(size=(30, 6))
    y = rng.normal(size=(30, 2))
    a = m.fit(x, y)
    z = (x - a["mean"]) / a["std"]
    b = np.asarray(a["slopes"])
    assert np.allclose(z.T @ (z @ b - (y - a["intercept"])) / len(x) + b, 0)
    assert np.allclose(a["mean"], x.mean(axis=0))


def test_selection_strict_positive_larger_side_and_tie():
    assert m.choose([-1, -2]) == 0 and m.choose([0, 0]) == 0
    assert m.choose([3, 2]) == 1 and m.choose([2, 3]) == -1 and m.choose([2, 2]) == 1


def test_delayed_wrong_raw_stop_side_rejected_even_adjusted_entry_recovers():
    r = row()
    r["phase"][23].open = 9985
    t = m.simulate(r, 1)
    assert t["status"] == "DELAYED_ENTRY_STOP_INVALID" and t["net"] == 0


def test_stop_frozen_and_delayed_risk_rejects_instead_of_moving_stop():
    r = row()
    r["phase"][23].open = 10100
    t = m.simulate(r, 1)
    assert t["status"] == "DELAYED_ENTRY_RISK_REJECTED" and t["stop"] == 9990 and t["net"] == 0


def test_minute_stop_adverse_gap_can_exceed_initial_cap():
    r = row()
    r["phase"][24].open = 9800
    r["phase"][24].low = 9700
    t = m.simulate(r, 1)
    assert t["reason"] == "STOP" and t["exit"] == 9790 and t["net"] < -1000
    assert t["initial_modelled_loss"] <= 1000


def test_time_exit_uses_open_without_future_high_low_close():
    r = row()
    before = m.simulate(r, 1)
    r["phase"][33].low = 1
    r["phase"][33].high = 99999
    r["phase"][33].close = 1
    assert m.simulate(r, 1) == before and before["reason"] == "TIME"


def test_time_open_gap_stop_priority():
    r = row()
    r["phase"][33].open = 9800
    assert m.simulate(r, 1)["reason"] == "STOP_GAP_AT_TIME"


def test_no_concurrent_entries_and_no_side_change_after_delay():
    r = row()
    second = copy.deepcopy(r)
    second["index"] = 30
    second["decision_at"] = second["phase"][30].start.isoformat()
    result = m.evaluate([r, second], [[1, -1], [-1, 2]], "ridge", 0)
    assert result["rows"][0]["side"] == 1
    assert result["rows"][1]["status"] == "POSITION_OR_PENDING_INTENT_OPEN"


def test_current_risk_rejection_is_zero_label():
    r = row()
    for b in r["phase"][15:20]:
        b.low = 9500
    t = m.simulate(r, 1)
    assert t["status"] == "CURRENT_STRUCTURE_OR_RISK_REJECTED" and t["net"] == 0


def test_model_freeze_and_chronological_holdout_in_saved_result():
    p = json.loads((m.ROOT / "lh-ridge-full-result.json").read_text())
    assert len(p["training_dates"]) == 81 and p["training_rows"] == 1134
    assert max(p["training_dates"]) < min(p["evaluation_periods"]["first"])
    assert p["qualifies_only_for_new_forward_study"] is False and p["activation_allowed"] is False
    training = p["training"]
    x = np.array([r["features"] for r in training])
    y = np.array([[float(r["long"]["net"]), float(r["short"]["net"])] for r in training])
    assert m.fit(x, y) == p["model"]
    for name, a in p["arms"].items():
        if "/ridge/" in name:
            assert a["summary"]["closed"] == 0
        for r in a["rows"]:
            if r["status"] == "CLOSED":
                assert D(r["initial_modelled_loss"]) <= 1000 and D(r["net"]) == m.net(
                    D(r["entry"]), D(r["exit"]), r["side"]
                )


def test_compact_evidence_omits_provider_rows_and_matches_local_fingerprints():
    import hashlib

    local = m.ROOT / "lh-ridge-full-result.json"
    full = json.loads(local.read_text())
    small = json.loads((m.HERE / "result.json").read_text())
    assert "training" not in small
    assert all("rows" not in arm for arm in small["arms"].values())
    assert small["local_only_full_result"]["sha256"] == hashlib.sha256(local.read_bytes()).hexdigest()
    assert small["training_matrix_sha256"] == m.fingerprint(full["training"])
    for key, arm in small["arms"].items():
        assert arm["summary"] == full["arms"][key]["summary"]
        assert arm["outcome_path_sha256"] == m.fingerprint(full["arms"][key]["rows"])
        assert arm["row_count"] == len(full["arms"][key]["rows"])
