from decimal import Decimal as D
import hashlib
import json
import replay as r


def phase(start=0):
    return dict(day="1970-01-01", start_ns=start * r.NS, end_ns=(start + 3600) * r.NS, open_shanghai="09:00")


def quote(second, seq=1):
    return (second * r.NS, D(10000), D(10005), D(20), D(30), seq)


def test_first_bucket_fresh_but_not_sufficient_then_same_gate_passes_two():
    p = phase()
    q = [quote(1), quote(4, 2), quote(59, 3), quote(61, 4), quote(89, 5)]
    early, _ = r.evaluate_phase(p, q, 5)
    warm, _ = r.evaluate_phase(p, q, 90)
    assert early["bucket_count"] == 1 and early["latest_event_age_le30_only"]
    assert early["adapter_strategy_data_status"] == "BLOCKED"
    assert warm["bucket_count"] == 2 and warm["latest_two_consecutive"]
    assert warm["adapter_strategy_data_status"] == "DATA_SUFFICIENT"


def test_after_cutoff_quotes_cannot_create_past_readiness():
    p = phase()
    before, _ = r.evaluate_phase(p, [quote(1)], 5)
    after, _ = r.evaluate_phase(p, [quote(1), quote(61, 2), quote(89, 3)], 5)
    assert before == after


def test_prior_phase_cannot_seed_current_two_buckets():
    p = phase(600)
    a, _ = r.evaluate_phase(p, [quote(599), quote(601, 2), quote(604, 3)], 5)
    assert a["bucket_count"] == 1 and a["adapter_strategy_data_status"] == "BLOCKED"


def test_warmup_is_not_unconditional_if_feed_starts_late():
    p = phase()
    a, _ = r.evaluate_phase(p, [quote(80)], 90)
    assert a["bucket_count"] == 1 and a["adapter_strategy_data_status"] == "BLOCKED"


def test_stale_latest_and_missing_minute_remain_rejected():
    p = phase()
    a, _ = r.evaluate_phase(p, [quote(1), quote(61, 2)], 180)
    assert a["latest_event_age_seconds"] == 119 and a["adapter_strategy_data_status"] == "BLOCKED"
    b, _ = r.evaluate_phase(p, [quote(1), quote(121, 2)], 125)
    assert not b["latest_two_consecutive"] and b["adapter_strategy_data_status"] == "BLOCKED"


def test_strategy_ninety_seconds_does_not_relax_thirty_second_jit_freshness():
    p = phase()
    a, _ = r.evaluate_phase(p, [quote(59), quote(61, 2)], 95)
    assert a["adapter_strategy_data_status"] == "DATA_SUFFICIENT"
    assert a["latest_event_age_seconds"] == 34 and not a["latest_event_age_le30_only"]


def test_future_availability_actual_predicate_rejects_and_no_q4_claim():
    p = phase()
    s, _ = r.snapshot(p, [quote(59), quote(89, 2)], 90)
    assert s["execution_authority"] is False and s["quality_level"] == "HISTORICAL_RESEARCH_UNQUALIFIED_NOT_Q4"
    s["research_quote_window"]["records"][-1]["available_time"] = r.iso(91 * r.NS)
    assert r.REGISTRY.assess(r.CONTRACT.binding, s)["status"] == "BLOCKED"


def test_exact_real_replay_and_local_payload_privacy():
    local = r.ROOT / "lh-opening-readiness-full.json"
    full = json.loads(local.read_text())
    small = json.loads((r.HERE / "result.json").read_text())
    assert "constructed_snapshots" not in small
    assert small["local_only_full_result"]["sha256"] == hashlib.sha256(local.read_bytes()).hexdigest()
    assert small["constructed_snapshots_sha256"] == r.digest(full["constructed_snapshots"])
    assert full["aggregates"]["5"]["data_sufficient"] == 0
    for delay in ("90", "120"):
        assert full["aggregates"][delay]["data_sufficient"] == 42
    assert full["active_requirement"]["max_age_seconds"] == 90
    assert full["real_Q4_proven"] is False and full["model_calls"] == full["production_simulation_calls"] == 0
    for snap in full["constructed_snapshots"]:
        cutoff = snap["snapshot_at"]
        assert snap["research_quote_window"]["requested_cutoff"] == cutoff
        for row in snap["research_quote_window"]["records"]:
            assert snap["phase_start"] <= row["event_time"] <= cutoff
