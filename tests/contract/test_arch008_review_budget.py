"""Injected time proves opt-in allocations without waiting or changing profiles."""

from dataclasses import replace
from datetime import datetime, timedelta
import json

import pytest

from futures_agent_os.adapters.codex_app_server import LocalProviderDeadlineExceeded
from futures_agent_os.agent_orchestration import arch_experts as experts
from futures_agent_os.agent_orchestration import v3_parallel
from test_arch_003_experts import MemoryJournal, Transport
from test_arch_008_strategy_data_graph import graph

REQUIRED = ["strategy", "pre_trade_critic", "portfolio", "risk_analyst"]


class Clock:
    def __init__(self, start):
        self.start = start
        self.elapsed = 0.0

    def monotonic(self):
        return self.elapsed

    def instant(self):
        return self.start + timedelta(seconds=self.elapsed)


def timed_graph(tmp_path, monkeypatch, durations, *, opted, age=0, phase_seconds=None):
    transport = Transport(roles=REQUIRED)
    owner, data, now, _ = graph(tmp_path, transport)
    root = json.loads(owner.registry.path.read_text())
    # Synthetic qualifications mirror existing long-timeout profiles. Neither
    # installed production profiles nor their receipts are modified.
    for role, entry in root["profiles"].items():
        profile = replace(experts.ExpertProfile(**entry["config"]), timeout_seconds=150)
        receipt = experts.invoke(profile, entry["qualification"]["input"], Transport())
        root["profiles"][role] = {"config": receipt["profile"]["config"], "qualification": receipt}
    root["activation"]["profiles_sha256"] = experts.digest(
        {r: e["qualification"]["profile_sha256"] for r, e in root["profiles"].items()}
    )
    owner.registry.path.write_text(experts.canonical(root))
    policy = dict(owner.execution_policy)
    if opted:
        policy["review_budget_mode"] = experts.RESERVED_REVIEW_BUDGET
    clock = Clock(now + timedelta(seconds=age))
    requests = {}

    def timed(request):
        role = request["instructions"].split("role=", 1)[1].split(".", 1)[0]
        requests[role] = request["timeout_seconds"]
        duration = durations.get(role, 0)
        clock.elapsed += min(duration, request["timeout_seconds"])
        if duration > request["timeout_seconds"]:
            raise LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")
        return transport(request)

    owner = experts.ExpertShadowCoordinator(owner.registry, timed, None, policy)
    if phase_seconds is not None:
        data["phase_end"] = (clock.start + timedelta(seconds=phase_seconds)).isoformat()

    class TimedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = clock.instant()
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    monkeypatch.setattr(experts, "datetime", TimedDatetime)
    monkeypatch.setattr(experts, "monotonic", clock.monotonic)
    monkeypatch.setattr(v3_parallel, "monotonic", clock.monotonic)
    return owner, data, clock, requests, transport


@pytest.mark.parametrize("select_seconds,old_synthesis_seconds", [(27, 27), (23, 31)])
@pytest.mark.parametrize("opted", [False, True])
def test_natural_synthesis_duration_gets_bounded_opt_in_time(
    tmp_path, monkeypatch, select_seconds, old_synthesis_seconds, opted
):
    durations = {
        "main_select": select_seconds,
        "strategy": 25,
        "pre_trade_critic": 14,
        "portfolio": 10,
        "risk_analyst": 12,
        "main_synthesize": 40.459,
    }
    owner, data, clock, requests, transport = timed_graph(tmp_path, monkeypatch, durations, opted=opted)
    result = owner.run(data, clock.start, MemoryJournal(), "allocation")
    if opted:
        assert result["candidate_ready"], result
        assert requests["main_synthesize"] >= 45
        assert result["graph_budget"]["max_wall_seconds"] == 170
        assert result["graph_budget"]["specialist_wall_seconds"] == 90
        assert result["graph_budget"]["synthesis_reserve_seconds"] == 45
        assert clock.elapsed < 170
    else:
        assert not result["candidate_ready"]
        assert requests["main_synthesize"] == old_synthesis_seconds
        assert result["traces"]["main_synthesize"]["timeout_classification"] == "LOCAL_TRANSPORT_TIMER"
        assert result["graph_budget"]["max_wall_seconds"] == 120
        assert "mode" not in result["graph_budget"]
    assert result["execution_authority"] is False and result["side_effects"] == []
    assert (
        result["traces"]["main_synthesize"]["input"]["expires_at"]
        == (datetime.fromisoformat(data["snapshot_at"]) + timedelta(minutes=5)).isoformat()
    )


def test_longer_critical_path_gets_90s_but_synthesis_keeps_45s(tmp_path, monkeypatch):
    durations = {
        "main_select": 35,
        "strategy": 35,
        "pre_trade_critic": 20,
        "portfolio": 15,
        "risk_analyst": 15,
        "main_synthesize": 40.459,
    }
    owner, data, clock, requests, _ = timed_graph(tmp_path, monkeypatch, durations, opted=True)
    result = owner.run(data, clock.start, MemoryJournal(), "reserved")
    assert result["candidate_ready"], result
    assert requests["main_synthesize"] == 45
    assert result["fan_in"]["total_usage"]["wall_millis"] == 85000
    assert clock.elapsed == pytest.approx(160.459)
    assert all(t["task"]["limits"]["max_wall_millis"] == 85000 for t in result["fan_in"]["executions"])


@pytest.mark.parametrize("age,phase_seconds", [(301, None), (0, 0)])
def test_artifact_expiry_and_phase_end_cannot_be_extended(tmp_path, monkeypatch, age, phase_seconds):
    owner, data, clock, requests, _ = timed_graph(
        tmp_path, monkeypatch, {}, opted=True, age=age, phase_seconds=phase_seconds
    )
    result = owner.run(data, clock.start, MemoryJournal(), "expired")
    assert not requests and not result["candidate_ready"]
    assert result["failure_code"] == "GRAPH_DEADLINE"
    assert owner._review_deadline(data, clock.start) <= clock.start


def test_near_expiry_narrows_provider_and_journal_deadline(tmp_path, monkeypatch):
    owner, data, clock, requests, _ = timed_graph(tmp_path, monkeypatch, {}, opted=True, age=250)
    assert owner._review_deadline(data, clock.start) == datetime.fromisoformat(data["snapshot_at"]) + timedelta(
        minutes=5
    )
    result = owner.run(data, clock.start, MemoryJournal(), "old-input")
    assert not requests  # Remaining 50s has no room before 45s reserve + 5s journal headroom.
    assert not result["candidate_ready"]
    assert result["graph_budget"]["effective_wall_seconds"] == 50


@pytest.mark.parametrize("mode", [None, True, 1, "", [], {}, "UNBOUNDED"])
def test_unknown_budget_modes_fail_closed(tmp_path, mode):
    owner, _, _, _ = graph(tmp_path, Transport())
    with pytest.raises(ValueError, match="INVALID_REVIEW_BUDGET_MODE"):
        experts.ExpertShadowCoordinator(
            owner.registry, owner.transport, None, {**owner.execution_policy, "review_budget_mode": mode}
        )


def test_journal_uses_opted_deadline_and_keeps_legacy_120(tmp_path, monkeypatch):
    owner, data, now, _ = graph(tmp_path, Transport(roles=[], candidate=False))
    deadlines = []

    class Journal(MemoryJournal):
        def __init__(self, engine, command, deadline):
            super().__init__()
            deadlines.append(deadline)

    monkeypatch.setattr(experts, "PostgresExpertJournal", Journal)
    from types import SimpleNamespace

    owner(SimpleNamespace(run_id="legacy"), data, now)
    opted = experts.ExpertShadowCoordinator(
        owner.registry,
        owner.transport,
        None,
        {**owner.execution_policy, "review_budget_mode": experts.RESERVED_REVIEW_BUDGET},
    )
    opted(SimpleNamespace(run_id="opted"), data, now)
    assert deadlines == [now + timedelta(seconds=120), now + timedelta(seconds=170)]
