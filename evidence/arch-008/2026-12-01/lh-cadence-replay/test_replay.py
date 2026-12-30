import copy
import hashlib
import json
from decimal import Decimal as D
import replay as m


def occ(t=600, end=3600, side=1):
    return dict(
        id=str(t * m.NS),
        day="2026-11-23",
        decision_ns=t * m.NS,
        phase_start_ns=0,
        phase_end_ns=end * m.NS,
        source_side=side,
        captured_10m=t % 600 == 0,
    )


def q(t, bid=10000, ask=10005, bq=120, aq=80, seq=1):
    return (t * m.NS, None if bid is None else D(bid), None if ask is None else D(ask), D(bq), D(aq), seq)


def approval(o, rows, branch):
    return m.approve(o, rows, [r[0] for r in rows], branch)


def test_occurrences_second_minute_not_every_persistent_minute():
    rows = [(s * m.NS, 10000, 10005, 120, 80) for s in range(0, 600, 60)]
    a, _ = m.occurrences(rows, [(0, 600 * m.NS)])
    assert len(a) == 1 and a[0]["decision_ns"] == 60 * m.NS and not a[0]["captured_10m"]


def test_missing_minute_resets_and_future_does_not_look_back():
    rows = [(s * m.NS, 10000, 10005, 120, 80) for s in (0, 120, 180)]
    a, _ = m.occurrences(rows, [(0, 240 * m.NS)])
    assert [r["decision_ns"] for r in a] == [180 * m.NS]
    b, _ = m.occurrences(rows + [(300 * m.NS, 10000, 10005, 80, 120)], [(0, 240 * m.NS)])
    assert a == b


def test_strict_three_minute_cannot_extend_original_thirty_seconds():
    a = approval(occ(), [], "main_3m_frozen")
    assert a["status"] == "OPPORTUNITY_EXPIRED" and a["earliest_entry_ns"] > a["entry_deadline_ns"]


def test_quick_entry_no_lookahead_and_exact_expiry():
    o = occ()
    rows = [q(600), q(631)]
    assert approval(o, rows, "quick_1s_frozen")["status"] == "NO_FRESH_ENTRY_BOOK_BEFORE_WINDOW_EXPIRY"
    rows = [q(630)]
    assert approval(o, rows, "quick_1s_frozen")["status"] == "READY"


def test_renewed_requires_same_original_side_not_later_replacement():
    o = occ()
    rows = [q(780, bq=80, aq=120), q(781)]
    a = approval(o, rows, "main_3m_renewed_diagnostic")
    assert a["status"] == "CONDITION_LOST_AT_APPROVAL" and a["entry_ns"] == 780 * m.NS


def test_exact_twenty_percent_revalidation_and_spread_first_book():
    o = occ()
    assert approval(o, [q(780)], "main_3m_renewed_diagnostic")["status"] == "READY"
    assert approval(o, [q(780, ask=10010), q(781)], "main_3m_renewed_diagnostic")["status"] == "ENTRY_SPREAD_REJECTED"


def test_phase_expiry_requires_full_ten_minute_path():
    o = occ(end=1400)
    assert approval(o, [q(800)], "main_3m_renewed_diagnostic")["status"] == "PHASE_OPPORTUNITY_EXPIRED"


def test_raw_bid_only_liquidation_is_valid():
    o = occ()
    rows = [q(601), q(1201, bid=10010, ask=None, seq=2)]
    a = approval(o, rows, "quick_1s_frozen")
    t = m.trade(o, a, rows, False, 0)
    assert t["status"] == "CLOSED" and t["reason"] == "TIME" and t["exit"] == 10010


def test_missing_ask_no_synthetic_short_exit():
    o = occ(side=-1)
    rows = [q(601), q(1201, bid=10060, ask=None, seq=2)]
    a = approval(o, rows, "quick_1s_frozen")
    t = m.trade(o, a, rows, False, 0)
    assert t["status"] == "UNRESOLVED" and t["exit"] is None and t["missing_liquidations"] == 1


def test_stop_priority_and_actual_gap_quote_before_time():
    o = occ()
    rows = [q(601), q(1201, bid=9800, ask=9805, seq=2)]
    a = approval(o, rows, "quick_1s_frozen")
    t = m.trade(o, a, rows, False, 1)
    assert t["reason"] == "STOP" and t["exit"] == 9795 and t["net"] < -1000
    assert t["initial_modelled_loss"] <= 1000


def test_daily_research_cap_and_unresolved_halting():
    o = occ()
    nextday = copy.deepcopy(o)
    nextday["day"] = "2026-11-24"
    nextday["id"] = "next"
    closed = dict(occurrence_id=o["id"], day=o["day"], status="CLOSED", net=D(-100), reason="STOP")
    out = m.account([o, o], [closed, closed], "all_minute")
    assert out["summary"]["closed"] == 1 and out["rows"][1]["status"] == "DAILY_RESEARCH_OPEN_CAP"
    unresolved = dict(occurrence_id=o["id"], day=o["day"], status="UNRESOLVED", net=None)
    out = m.account([o, nextday], [unresolved, closed], "all_minute")
    assert out["rows"][1]["status"] == "HALTED_AFTER_UNRESOLVED"


def test_capture_filter_independent_of_execution():
    o = occ(t=601)
    tr = dict(occurrence_id=o["id"], day=o["day"], status="OPPORTUNITY_EXPIRED", net=D(0))
    assert m.account([o], [tr], "phase_10minute")["summary"]["occurrence_rows"] == 0
    assert m.account([o], [tr], "all_minute")["summary"]["occurrence_rows"] == 1


def test_compact_privacy_and_exact_local_fingerprints():
    local = m.ROOT / "lh-cadence-full-result.json"
    full = json.loads(local.read_text())
    small = json.loads((m.HERE / "result.json").read_text())
    for k in ("occurrences", "approvals", "paths"):
        assert k not in small
    assert small["local_only_full_result"]["sha256"] == hashlib.sha256(local.read_bytes()).hexdigest()
    assert small["occurrences_sha256"] == m.fingerprint(full["occurrences"])
    for k, a in small["accounts"].items():
        assert "rows" not in a and a["outcome_path_sha256"] == m.fingerprint(full["accounts"][k]["rows"])
    assert sum(d["occurrences"] for d in small["detection"].values()) == 541
    assert sum(d["phase_10minute_captured"] for d in small["detection"].values()) == 52
    assert full["approval_reach"]["main_3m_frozen"] == {"OPPORTUNITY_EXPIRED": 541}
    assert full["activation_allowed"] is False


def test_phase_boundary_resets_persistence():
    rows = [(s * m.NS, 10000, 10005, 120, 80) for s in (0, 600, 660)]
    a, _ = m.occurrences(rows, [(0, 60 * m.NS), (600 * m.NS, 720 * m.NS)])
    assert [r["decision_ns"] for r in a] == [660 * m.NS]
