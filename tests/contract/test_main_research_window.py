from dataclasses import replace
from types import SimpleNamespace
from datetime import timedelta
import json

from futures_agent_os.shared_kernel import RecordedAt
from futures_agent_os.agent_orchestration.research_model_view import research_model_view
from test_market_snapshot_contracts import snapshot, quote, at

from futures_agent_os.adapters.main_market_ingress import MainMarketIngress


def point(minute=0, seconds=0):
    time = RecordedAt.from_datetime(at(14, minute).value + timedelta(seconds=seconds))
    return snapshot(as_of=time, observations=(quote(event=time, available=time, ingested=time),))


def ingress():
    return MainMarketIngress(account_id="account", decision_scope="scope", instruments=("SHFE.AG2606",))


def project(owner, market):
    return owner.projection(None, owner.events("SHFE.AG2606", market.as_of.value)[0], market.as_of.value)


def test_live_sequence_reaches_model_while_current_record_and_execution_stay_current():
    owner = ingress()
    first, second = point(), point(1)
    owner.publish(first)
    event = owner.events("SHFE.AG2606", first.as_of.value)[0]
    owner.publish(second)
    projection = project(owner, second)
    assert len(projection["quote_records"]) == 1
    window = projection["research_quote_window"]
    assert len(window["records"]) == 2
    assert window["records"][0]["snapshot_id"] == str(first.snapshot_id)
    assert window["execution_authority"] is False
    assert window["complete_tick_path"] is False
    assert window["frozen_experiment_clock_satisfied"] is False
    assert research_model_view(projection)["research_quote_window"] == window
    assert owner.current("SHFE.AG2606", RecordedAt.from_datetime(second.as_of.value + timedelta(seconds=31))) is None
    past = owner.projection(None, event, first.as_of.value)
    assert all(row["as_of"] <= first.as_of.value.isoformat() for row in past["research_quote_window"]["records"])


def test_same_minute_latest_sample_memory_bound_and_missing_minutes():
    owner = ingress()
    owner.publish(point())
    owner.publish(point(0, 10))
    assert len(project(owner, point(0, 10))["research_quote_window"]["records"]) == 1
    owner.publish(point(2))
    assert project(owner, point(2))["research_quote_window"]["missing_minute_buckets"] == 1
    for minute in range(3, 30):
        owner.publish(point(minute))
    result = project(owner, point(29))
    assert len(result["research_quote_window"]["records"]) == 16
    assert len(json.dumps(result)) < 24000


def test_cutoff_preserves_actual_book_when_later_publication_replaced_the_minute():
    owner = ingress()
    earlier, selected, later = point(), point(1, 2), point(1, 4)
    for item in (earlier, selected, later):
        owner.publish(item)
    frozen = project(owner, selected)
    records = frozen["research_quote_window"]["records"]
    assert [r["snapshot_id"] for r in records] == [str(earlier.snapshot_id), str(selected.snapshot_id)]
    assert records[-1]["snapshot_sha256"] == frozen["quote_records"][0]["snapshot_sha256"]
    assert records[-1]["observation_sha256"] == frozen["quote_records"][0]["observation_sha256"]
    # Reading a past cutoff must never roll back the actual minute bucket.
    assert project(owner, later)["research_quote_window"]["records"][-1]["snapshot_id"] == str(later.snapshot_id)
    event = owner.events("SHFE.AG2606", selected.as_of.value)[0]
    for second in (5, 6):
        owner.publish(point(1, second))
    unavailable = owner.projection(None, event, selected.as_of.value)
    assert unavailable["quote_records"] == []
    assert [r["snapshot_id"] for r in unavailable["research_quote_window"]["records"]] == [str(earlier.snapshot_id)]


def test_publication_during_projection_cannot_mix_current_and_sampled_source(monkeypatch):
    from futures_agent_os.reference_market_data import proposal_reference

    owner = ingress()
    prior, selected, later = point(), point(1, 2), point(1, 3)
    owner.publish(prior)
    owner.publish(selected)
    original = proposal_reference.simulation_rule_inputs

    def publish_after_selection(source):
        owner.publish(later)
        return original(source)

    monkeypatch.setattr(proposal_reference, "simulation_rule_inputs", publish_after_selection)
    view = project(owner, selected)
    assert (
        view["research_quote_window"]["records"][-1]["snapshot_sha256"] == view["quote_records"][0]["snapshot_sha256"]
    )


def test_restart_warmup_and_foreign_phase_exclusion():
    owner = ingress()
    owner.publish(point())
    event = owner.events("SHFE.AG2606", point().as_of.value)[0]
    window = project(owner, point())["research_quote_window"]
    assert window["status"] == "WARMUP"
    foreign = replace(event, phase_start=event.phase_start + timedelta(hours=1))
    assert owner.projection(None, foreign, point().as_of.value)["research_quote_window"]["records"] == []
    assert ingress().projection(None, event, point().as_of.value)["research_quote_window"]["status"] == "WARMUP"


def test_future_availability_and_snapshot_never_enter_historical_window():
    owner = ingress()
    first, future = point(), point(1)
    owner.publish(first)
    event = owner.events("SHFE.AG2606", first.as_of.value)[0]
    owner.publish(future)
    result = owner.projection(None, event, first.as_of.value)
    assert len(result["research_quote_window"]["records"]) == 1
    bad_quote = replace(future.active_observations[0], available_time=at(14, 2), ingested_at=at(14, 2))
    # Test the window's defensive filter independently of Q4 publication admission.
    bad = SimpleNamespace(
        as_of=future.as_of,
        snapshot_id=future.snapshot_id,
        expected_content_sha256=future.expected_content_sha256,
        active_observations=(bad_quote,),
    )
    owner._research["SHFE.AG2606"].append((owner._phase(future), at(14, 1).value, bad))
    result = owner._research_window(event, at(14, 1).value)
    assert all(row["available_time"] <= row["as_of"] for row in result["records"])
    assert len(result["records"]) == 2
    stale = owner._research_window(event, at(14, 30).value)
    assert stale["records"] == []


def test_new_phase_resets_old_samples_and_distinct_instrument_cannot_mix(monkeypatch):
    owner = ingress()
    owner.publish(point())
    original_phase = owner._phase(point())
    new_phase = (original_phase[0], "next-session", original_phase[2], original_phase[3])
    monkeypatch.setattr(owner, "_phase", lambda _: new_phase)
    owner.publish(point(1))
    assert len(owner._research["SHFE.AG2606"]) == 1
    assert owner._research["SHFE.AG2606"][0][0] == new_phase


def test_all_actual_model_request_inputs_receive_window(tmp_path):
    from datetime import UTC, datetime
    from test_arch_003_experts import coordinator, MemoryJournal, Transport, snapshot as research_snapshot

    owner = ingress()
    owner.publish(point())
    owner.publish(point(1))
    window = project(owner, point(1))["research_quote_window"]
    now = datetime.now(UTC)
    source = research_snapshot(now)
    source["research_quote_window"] = window
    transport = Transport()
    result = coordinator(tmp_path, now, transport).run(source, now, MemoryJournal(), "window-input-test")
    for role in ("main_select", "market_regime", "main_synthesize"):
        assert role in transport.calls
        assert transport.inputs[role]["snapshot"]["research_quote_window"] == window
    assert result["execution_authority"] is False
