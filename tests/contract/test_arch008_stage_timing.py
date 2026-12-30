"""Offline fake-clock evidence; no provider, database or service calls."""

from contextlib import contextmanager
from threading import Event, Thread

import pytest

from futures_agent_os.agent_orchestration import arch_experts as experts
from futures_agent_os.agent_orchestration.stage_timing import MAX_SPANS, StageTiming
from test_arch008_review_budget import timed_graph
from test_arch_003_experts import MemoryJournal


def test_stage_clock_labels_bound_and_exception_propagation():
    clock = [4.0]
    timing = StageTiming(lambda: clock[0], 4.0)
    with pytest.raises(LookupError, match="private payload"):
        with timing.span("journal_get", "strategy"):
            clock[0] += 1.25
            raise LookupError("private payload")
    for _ in range(MAX_SPANS + 2):
        with timing.span("compaction"):
            pass
    evidence = timing.freeze()
    assert evidence["elapsed_millis"] == 1250
    assert len(evidence["spans"]) == MAX_SPANS and evidence["dropped_spans"] == 3
    assert evidence["spans"][0] == {
        "stage": "journal_get",
        "role": "strategy",
        "start_millis": 0,
        "end_millis": 1250,
        "duration_millis": 1250,
        "status": "RAISED",
    }
    assert "private payload" not in str(evidence)


def test_late_cancelled_completion_cannot_change_frozen_evidence():
    clock = [0.0]
    timing = StageTiming(lambda: clock[0], 0.0)
    entered, release = Event(), Event()

    def worker():
        with timing.span("provider_transport", "strategy"):
            entered.set()
            assert release.wait(2)

    thread = Thread(target=worker)
    thread.start()
    assert entered.wait(2)
    clock[0] = 90.0
    evidence = timing.freeze()
    assert evidence["spans"][0]["status"] == "IN_FLIGHT"
    release.set()
    thread.join(2)
    assert not thread.is_alive()
    assert timing.freeze() == evidence
    assert "end_millis" not in evidence["spans"][0]


def test_fake_graph_separates_local_qualification_journal_and_provider_gaps(tmp_path, monkeypatch):
    durations = {
        role: 0.2
        for role in ["main_select", "strategy", "pre_trade_critic", "portfolio", "risk_analyst", "main_synthesize"]
    }
    owner, data, clock, requests, _ = timed_graph(tmp_path, monkeypatch, durations, opted=True)
    resolve = owner.registry.resolve

    def slow_resolve(*args):
        clock.elapsed += 1
        return resolve(*args)

    monkeypatch.setattr(owner.registry, "resolve", slow_resolve)

    class SlowJournal(MemoryJournal):
        def get(self, *args):
            clock.elapsed += 0.5
            return super().get(*args)

        def put(self, *args):
            clock.elapsed += 0.25
            return super().put(*args)

    result = owner.run(data, clock.start, SlowJournal(), "stage-timing")
    spans = result["stage_timing"]["spans"]
    assert result["candidate_ready"] and not result["execution_authority"]
    assert all(s["duration_millis"] == 1000 for s in spans if s["stage"] == "role_resolve")
    assert all(s["duration_millis"] == 0 for s in spans if s["stage"] == "cap_discovery")
    assert all(s["duration_millis"] == 500 for s in spans if s["stage"] == "journal_get")
    assert all(s["duration_millis"] == 750 for s in spans if s["stage"] == "journal_put")
    assert all(s["duration_millis"] == 200 for s in spans if s["stage"] == "provider_transport")
    assert len([s for s in spans if s["stage"] == "cap_discovery"]) == 4
    assert len([s for s in spans if s["stage"] == "provider_transport"]) == 6
    assert {"compaction", "worker_prepare", "fanin_prepare", "fanin_wait", "synthesis_prepare", "final_validation"} <= {
        s["stage"] for s in spans
    }
    assert result["stage_timing"]["elapsed_millis"] == pytest.approx(clock.elapsed * 1000)
    assert len(requests) == 6
    # Timings do not enter a provider prompt or checkpoint request hash.
    assert all("stage_timing" not in str(t["input"]) for t in result["traces"].values())


def test_observation_does_not_change_graph_results_or_dispatch_budgets(tmp_path, monkeypatch):
    durations = {"main_select": 3, "strategy": 5, "main_synthesize": 2}
    owner, data, clock, requests, _ = timed_graph(tmp_path, monkeypatch, durations, opted=True)
    observed = owner.run(data, clock.start, MemoryJournal(), "same-run")
    recorded_requests = dict(requests)

    class DisabledTiming:
        def __init__(self, *_):
            pass

        @contextmanager
        def span(self, *_):
            yield

        def freeze(self):
            return {}

    monkeypatch.setattr(experts, "StageTiming", DisabledTiming)
    clock.elapsed = 0
    requests.clear()
    unobserved = owner.run(data, clock.start, MemoryJournal(), "same-run")
    observed.pop("stage_timing")
    unobserved.pop("stage_timing")
    assert observed == unobserved
    assert requests == recorded_requests
