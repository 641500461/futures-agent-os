"""Disposable PostgreSQL job leasing; no provider/model/trading effects."""

from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
import pytest
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.research_refresh import RefreshPorts, RefreshJobs, ResearchRefresh, window_key

pytestmark = pytest.mark.skipif(
    "fao_arch008_refresh_" not in os.environ.get("FAO_DATABASE_URL", ""),
    reason="disposable refresh PostgreSQL required",
)


@pytest.fixture
def engine():
    e = create_engine(os.environ["FAO_DATABASE_URL"])
    with e.begin() as c:
        c.execute(text("DELETE FROM agent_checkpoint.research_refresh_job"))
    yield e
    e.dispose()


@pytest.fixture
def setup(engine):
    with engine.connect() as c:
        now = c.execute(text("SELECT clock_timestamp()")).scalar_one()
    scope = {
        "account_id": "simulation_account_00000000-0000-7ab7-8a7f-87706400befa",
        "decision_scope": "prod-ag2612-simulation",
        "strategy_ref": "grok-bot-discretionary-v1",
        "instrument": "SHFE.AG2612",
        "last_completed_close": (now - timedelta(hours=1)).isoformat(),
        "target_close": (now + timedelta(hours=1)).isoformat(),
        "criterion_policy": "policy-v2",
    }
    calls = []

    def preflight(c, n):
        calls.append("preflight")
        return scope

    def fetch(s):
        calls.append("fetch")
        return {"dataset": "immutable-source"}

    def prepare(s, source):
        calls.append("prepare")
        return {"facts": "forty", "negatives": list(range(121))}

    def originate(stage, s):
        assert len(stage["negatives"]) == 121
        calls.append("model")
        return {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "entries": []}

    def validate(stage, entry, key):
        calls.append("validate")
        return {"entry": entry, "job_key": key}

    def publish(c, s, source, results):
        calls.append("publish")

    def manual(s, m):
        calls.append("manual")
        return m

    return scope, calls, RefreshPorts(preflight, fetch, prepare, originate, validate, publish, manual)


def row(engine, key):
    with engine.connect() as c:
        return dict(
            c.execute(text("SELECT * FROM agent_checkpoint.research_refresh_job WHERE job_key=:k"), {"k": key})
            .mappings()
            .one()
        )


def test_concurrent_claim_has_one_lease_and_fenced_old_worker(engine, setup):
    scope, _, _ = setup
    jobs = RefreshJobs(engine)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda owner: jobs.claim(scope, owner), ["a", "b"]))
    assert sum(r is not None for r in results) == 1
    first = next(r for r in results if r)
    with engine.begin() as c:
        c.execute(
            text("UPDATE agent_checkpoint.research_refresh_job SET lease_until=clock_timestamp()-interval '1 second'")
        )
    second = jobs.claim(scope, "new")
    assert second["fencing_token"] > first["fencing_token"]
    with pytest.raises(ValueError, match="LEASE_LOST"):
        jobs.checkpoint(first, "SOURCE_READY", {})


def test_decline_is_terminal_no_changed_artifact_or_profile_second_call(engine, setup):
    scope, calls, ports = setup
    worker = ResearchRefresh(engine, ports)
    assert worker.tick() == "DECLINE"
    scope.update(dataset_id="new", code_hash="new", profile="new")
    assert worker.tick() == "NO_NEW_WORK"
    assert calls.count("model") == 1 and calls.count("fetch") == 1 and calls.count("publish") == 1
    assert row(engine, window_key(scope))["state"] == "DECLINE"


def test_crash_after_reservation_is_unknown_never_recalled(engine, setup):
    scope, calls, ports = setup
    jobs = RefreshJobs(engine)
    j = jobs.claim(scope, "dead")
    jobs.checkpoint(j, "MODEL_RESERVED", {"stage": {}}, reserve=True)
    with engine.begin() as c:
        c.execute(
            text("UPDATE agent_checkpoint.research_refresh_job SET lease_until=clock_timestamp()-interval '1 second'")
        )
    assert ResearchRefresh(engine, ports).tick() == "NO_NEW_WORK"
    assert row(engine, window_key(scope))["state"] == "UNKNOWN" and "model" not in calls


def test_provider_exception_unknown_not_source_retry(engine, setup):
    scope, calls, ports = setup

    def fail(*a):
        calls.append("model")
        raise TimeoutError("private provider text")

    worker = ResearchRefresh(engine, replace(ports, originate=fail))
    assert worker.tick() == "UNKNOWN" and worker.tick() == "NO_NEW_WORK"
    assert calls.count("model") == 1


def test_recover_durable_response_without_model_or_fetch(engine, setup):
    scope, calls, ports = setup
    jobs = RefreshJobs(engine)
    j = jobs.claim(scope, "old")
    cp = {"source": {}, "stage": {}, "outcome": {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "entries": []}}
    jobs.checkpoint(j, "MODEL_RESERVED", {"source": {}, "stage": {}}, reserve=True)
    jobs.checkpoint(j, "MODEL_COMPLETE", cp)
    with engine.begin() as c:
        c.execute(
            text("UPDATE agent_checkpoint.research_refresh_job SET lease_until=clock_timestamp()-interval '1 second'")
        )
    assert ResearchRefresh(engine, ports).tick() == "DECLINE"
    assert "model" not in calls and "fetch" not in calls


def test_source_retry_backoff_and_two_attempt_cap(engine, setup):
    scope, calls, ports = setup

    def fail(s):
        calls.append("fetch")
        raise ValueError("private login detail")

    worker = ResearchRefresh(engine, replace(ports, fetch_store=fail))
    assert worker.tick() == "SOURCE_UNAVAILABLE"
    assert worker.tick() == "NO_NEW_WORK"
    with engine.begin() as c:
        c.execute(
            text(
                "UPDATE agent_checkpoint.research_refresh_job SET next_attempt_at=clock_timestamp()-interval '1 second'"
            )
        )
    assert worker.tick() == "SOURCE_UNAVAILABLE" and worker.tick() == "NO_NEW_WORK"
    assert row(engine, window_key(scope))["state"] == "NEED_MORE_DATA" and calls.count("fetch") == 2


def test_publish_and_checkpoint_roll_back_if_final_qualification_fails(engine, setup):
    scope, calls, ports = setup

    def gate(c, n):
        if "publish" in calls:
            raise ValueError("qualification expired")
        return scope

    worker = ResearchRefresh(engine, replace(ports, preflight=gate))
    with pytest.raises(ValueError, match="qualification expired"):
        worker.tick()
    assert row(engine, window_key(scope))["state"] == "VALIDATED"
    assert calls.count("model") == 1


def test_manual_decline_import_preserves_provenance_and_never_calls_model(engine, setup):
    scope, calls, ports = setup
    manual = {
        "source": {"original": "actual"},
        "stage": {},
        "outcome": {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "entries": []},
        "original_request_ref": "original-provider-request",
    }
    assert ResearchRefresh(engine, ports).tick(manual=manual) == "DECLINE"
    assert "fetch" not in calls and "model" not in calls and "manual" in calls
    assert row(engine, window_key(scope))["checkpoint"]["original_request_ref"] == "original-provider-request"


def test_each_distinct_frozen_proposal_validation_once_and_duplicate_rejected(engine, setup):
    scope, calls, ports = setup

    def proposed(stage, s):
        calls.append("model")
        return {"status": "PROPOSED", "entries": [{"semantic_key": "a"}, {"semantic_key": "b"}]}

    worker = ResearchRefresh(engine, replace(ports, originate=proposed))
    assert worker.tick() == "PUBLISHED" and worker.tick() == "NO_NEW_WORK"
    assert calls.count("validate") == 2 and calls.count("model") == 1


def test_all_applicable_old_negatives_reach_origination(engine, setup):
    _, calls, ports = setup
    assert ResearchRefresh(engine, ports).tick() == "DECLINE"  # originate asserts121 rows
    assert "model" in calls


def test_reviewed_failed_manual_attempt_consumes_window_unknown(engine, setup):
    scope, calls, ports = setup
    manual = {
        "outcome": {"status": "UNKNOWN"},
        "original_attempts": [{"status": "FAILED", "usage": "UNKNOWN", "ref": "actual-request"}],
    }
    worker = ResearchRefresh(engine, ports)
    assert worker.tick(manual=manual) == "UNKNOWN"
    assert worker.tick() == "NO_NEW_WORK"
    assert "fetch" not in calls and "model" not in calls
    assert row(engine, window_key(scope))["checkpoint"]["original_attempts"] == manual["original_attempts"]


def test_recover_immutable_completed_outcome_after_model_reservation(engine, setup):
    scope, calls, ports = setup
    jobs = RefreshJobs(engine)
    j = jobs.claim(scope, "dead")
    cp = {"source": {}, "stage": {}, "qualified_profile_sha256": "original"}
    jobs.checkpoint(j, "MODEL_RESERVED", cp, reserve=True)
    with engine.begin() as c:
        c.execute(
            text("UPDATE agent_checkpoint.research_refresh_job SET lease_until=clock_timestamp()-interval '1 second'")
        )

    def recover(saved, job):
        assert saved == cp and job["input_sha256"]
        calls.append("recover")
        return {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "entries": []}

    worker = ResearchRefresh(engine, replace(ports, recover=recover))
    assert worker.tick() == "DECLINE"
    assert "recover" in calls and "model" not in calls and "fetch" not in calls


from test_arch_008_research_proposals import prepared as proposal_fixture, fixture_rejected_payload  # noqa: E402,F401


@pytest.fixture
def prepared(request):
    return request.getfixturevalue("proposal_fixture")


def test_known_semantic_reject_keeps_accept_result_only_without_retry_loop(
    engine, setup, prepared, tmp_path, monkeypatch
):
    from dataclasses import replace as replace_value
    from types import SimpleNamespace
    from futures_agent_os.agent_orchestration.research_refresh import InstalledRefreshPorts
    from futures_agent_os.agent_orchestration.research_proposals import (
        publish_proposal_experiment,
        proposal_semantic_key,
    )
    from futures_agent_os.research_experiment.mvp_r_003.contracts import ResearchFinalVerdict, FinalVerdict
    from futures_agent_os.learning_review.arch_learning import normalized, digest
    from futures_agent_os.reference_market_data import LocalFileDataStore
    from futures_agent_os.adapters import tqsdk_research_bars
    from futures_agent_os.shared_kernel import EntityId

    scope, _, _ = setup
    entry = prepared[-1]
    payload = fixture_rejected_payload(entry)
    with engine.begin() as c:
        c.execute(text("DELETE FROM agent_shadow.research_proposal_experiment"))
        c.execute(text("DELETE FROM agent_shadow.research_proposal"))
        publish_proposal_experiment(c, account_id=scope["account_id"], entry=entry, payload=payload)
    verdict = replace_value(ResearchFinalVerdict.hydrate(payload["verdict"]), verdict=FinalVerdict.ACCEPT)
    accepted = {**payload, "verdict": normalized(verdict.to_dict())}
    accepted.pop("content_sha256")
    accepted["content_sha256"] = digest({k: v for k, v in accepted.items() if k != "recorded_at"})
    monkeypatch.setattr(LocalFileDataStore, "get", lambda *a: SimpleNamespace(manifest="immutable-fixture-manifest"))
    monkeypatch.setattr(tqsdk_research_bars, "publish_research_bars", lambda *a: None)
    adapter = object.__new__(InstalledRefreshPorts)
    source = {
        "root": str(tmp_path),
        "normalized_dataset_id": str(EntityId.deterministic("dataset", "test-refresh-only")),
    }
    with engine.begin() as c:
        adapter.publish(
            c, scope, source, [{"entry": entry, "payload": accepted, "semantic_key": proposal_semantic_key(entry)}]
        )
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM agent_shadow.research_proposal")).scalar_one() == 0
        assert (
            c.execute(
                text("SELECT count(*) FROM agent_shadow.research_proposal_experiment WHERE verdict='REJECT'")
            ).scalar_one()
            == 1
        )
