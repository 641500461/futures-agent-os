import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace
import numpy as np
import replay as f


def row(day="2026-11-23", index=20):
    date = datetime.fromisoformat(day).replace(tzinfo=timezone.utc) + timedelta(hours=1)
    p = [
        SimpleNamespace(start=date + timedelta(minutes=i), open=10000, high=10005, low=9995, close=10000)
        for i in range(75)
    ]
    return dict(day=day, phase=p, index=index, decision_at=p[index].start.isoformat(), features=[0.0] * 6)


def quote(r, index, bid, ask, seq=1):
    return (f.nano(r["phase"][index].start), None if bid is None else D(bid), None if ask is None else D(ask), seq)


def test_parent_protocol_and_original_fit_unchanged():
    p = json.loads((f.ROOT / "lh-friction-full-result.json").read_text())
    parent = json.loads((f.m.HERE / "result.json").read_text())
    assert p["models"]["original_2ticks"] == parent["model"]
    assert hashlib.sha256((f.m.HERE / "protocol.json").read_bytes()).hexdigest() == f.P["frozen_parent_sha256"]


def test_cost_mapping_and_fees_not_changed():
    r = row()
    for name, extra in f.P["minute_fits"].items():
        t = f.m.simulate(r, 1, extra)
        assert t["entry"] == 10000 + (2 + extra) * 5
        assert t["net"] == f.m.net(t["entry"], t["exit"], 1)
    assert f.m.fees(D(10000), D(10000)) == 64


def test_tick_actual_book_zero_adverse_and_stress():
    r = row()
    qs = [quote(r, 23, 10000, 10005), quote(r, 33, 10010, 10015, 2)]
    a = f.tick_trade(r, qs, 1, 0)
    b = f.tick_trade(r, qs, 1, 1)
    assert a["entry"] == 10005 and a["exit"] == 10010
    assert b["entry"] == 10010 and b["exit"] == 10005
    assert a["stop"] == b["stop"] == 9990
    assert a["net"] == f.m.net(a["entry"], a["exit"], 1)


def test_entry_validates_liquidation_side_not_just_adverse_adjusted_entry():
    r = row()
    qs = [quote(r, 23, 9985, 10005), quote(r, 33, 10010, 10015, 2)]
    assert f.tick_trade(r, qs, 1, 0)["status"] == "DELAYED_ENTRY_STOP_INVALID"


def test_long_can_liquidate_bid_only_short_ask_only():
    r = row()
    qs = [quote(r, 23, 10000, 10005), quote(r, 33, 10010, None, 2)]
    assert f.tick_trade(r, qs, 1, 0)["status"] == "CLOSED"
    short = [quote(r, 23, 10000, 10005), quote(r, 33, None, 9995, 2)]
    assert f.tick_trade(r, short, -1, 0)["status"] == "CLOSED"


def test_short_missing_ask_unresolved_never_bid_fill():
    r = row()
    qs = [quote(r, 23, 10000, 10005), quote(r, 33, 10060, None, 2)]
    a = f.tick_trade(r, qs, -1, 0)
    assert a["status"] == "UNRESOLVED" and a["exit"] is None and a["unavailable_liquidations"] == 1


def test_quote_after_entry_deadline_unavailable():
    r = row()
    q = list(quote(r, 23, 10000, 10005))
    q[0] += 31 * 10**9
    assert f.tick_trade(r, [tuple(q)], 1, 0)["status"] == "ENTRY_UNAVAILABLE"


def test_stop_priority_at_time_gap_uses_observed_liquidation():
    r = row()
    qs = [quote(r, 23, 10000, 10005), quote(r, 33, 9800, 9805, 2)]
    a = f.tick_trade(r, qs, 1, 0)
    assert a["reason"] == "STOP" and a["exit"] == 9800 and a["net"] < -1000


def test_rejection_does_not_consume_daily_research_cap():
    a = row()
    b = row(index=30)
    for bar in a["phase"][15:20]:
        bar.low = 9500
    out = f.evaluate([a, b], [[1, -1], [1, -1]], -1)
    assert out["rows"][0]["status"] == "CURRENT_STRUCTURE_OR_RISK_REJECTED"
    assert out["rows"][1]["status"] == "CLOSED"


def test_opening_consumes_daily_research_cap():
    a = row()
    b = row(index=40)
    out = f.evaluate([a, b], [[1, -1], [1, -1]], -1)
    assert out["rows"][0]["status"] == "CLOSED" and out["rows"][1]["status"] == "DAILY_RESEARCH_OPEN_CAP"


def test_unresolved_halts_future_dates():
    a = row()
    b = row(day="2026-11-24")
    qs = [quote(a, 23, 10000, 10005), quote(a, 33, 10060, None, 2)]
    out = f.evaluate([a, b], [[-1, 1], [-1, 1]], 0, {a["day"]: qs, b["day"]: []})
    assert out["rows"][0]["status"] == "UNRESOLVED" and out["rows"][1]["status"] == "HALTED_AFTER_UNRESOLVED"


def test_compact_excludes_rows_and_fingerprints_local_exact():
    local = f.ROOT / "lh-friction-full-result.json"
    full = json.loads(local.read_text())
    p = json.loads((f.HERE / "result.json").read_text())
    assert (
        "training" not in p and p["local_only_full_result"]["sha256"] == hashlib.sha256(local.read_bytes()).hexdigest()
    )
    for key, value in full["training"].items():
        assert p["training_sha256"][key] == f.m.fingerprint(value)
    for group in ("minute", "tick"):
        for key, arm in p[group].items():
            assert "rows" not in arm or isinstance(arm["rows"], int)
            assert arm["outcome_path_sha256"] == f.m.fingerprint(full[group][key]["rows"])


def test_model_all_fits_early_only_and_predictions_identical_for_tick():
    full = json.loads((f.ROOT / "lh-friction-full-result.json").read_text())
    for name, labels in full["training"].items():
        x = np.array([r["features"] for r in labels])
        y = np.array([[float(r["long"]["net"]), float(r["short"]["net"])] for r in labels])
        assert f.m.fit(x, y) == full["models"][name]
        assert max(r["day"] for r in labels) < min(full["minute_periods"]["first"])
    expected = {}
    for key, a in full["minute"].items():
        if key.startswith("near_1tick/"):
            expected.update({r["decision_at"]: (r["predicted_long_net"], r["predicted_short_net"]) for r in a["rows"]})
    for a in full["tick"].values():
        for r in a["rows"]:
            assert (r["predicted_long_net"], r["predicted_short_net"]) == expected[r["decision_at"]]
    assert not full["activation_allowed"] and not full["qualifies_only_for_separate_forward_study"]
