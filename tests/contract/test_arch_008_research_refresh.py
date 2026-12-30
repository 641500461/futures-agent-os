"""Offline contracts. Synthetic qualification output is never market evidence."""

from datetime import datetime, UTC, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import json
import pytest
from futures_agent_os.agent_orchestration.research_refresh import (
    window_key,
    check_scope,
    InstalledRefreshPorts,
    qualification_fixture,
    qualify_research_profile,
    immutable_json,
)
from futures_agent_os.research_experiment.validation_tools import ValidationConfig
from futures_agent_os.shared_kernel import EntityId
from futures_agent_os.learning_review.arch_learning import digest
from test_arch_008_research_proposals import native_transport


@pytest.fixture
def validation():
    return ValidationConfig(
        EntityId.deterministic("research_validation_config", "synthetic-refresh"),
        1,
        20,
        5,
        5,
        20,
        Decimal("0.001"),
        Decimal("1"),
        Decimal("1"),
        (Decimal("1"), Decimal("2")),
        2,
    )


def test_window_key_cannot_reset_with_new_profile_dataset_code_or_prose():
    scope = {
        k: k
        for k in (
            "account_id",
            "decision_scope",
            "strategy_ref",
            "instrument",
            "last_completed_close",
            "target_close",
            "criterion_policy",
        )
    }
    scope.update(last_completed_close="2026-11-05T07:00:00Z", target_close="2026-11-06T07:00:00Z")
    original = window_key(scope)
    scope.update(dataset_id="different", code_sha="new", profile_sha="new", prose="new")
    assert window_key(scope) == original
    scope["criterion_policy"] = "explicit-revision"
    assert window_key(scope) != original


def test_scope_uses_explicit_contract_and_account_and_rejects_invalid_identity_or_expiry():
    now = datetime(2026, 11, 6, tzinfo=UTC)
    s = {
        "account_id": "simulation_account_00000000-0000-7ab7-8a7f-87706400befa",
        "instrument": "SHFE.AG2612",
        "decision_scope": "prod-ag2612-simulation",
        "strategy_ref": "grok-bot-discretionary-v1",
        "last_completed_close": (now - timedelta(hours=1)).isoformat(),
        "target_close": (now + timedelta(hours=1)).isoformat(),
    }
    check_scope(s, now)
    check_scope({**s, "instrument": "DCE.P2701", "decision_scope": "configured-p-simulation"}, now)
    for k, v in [("account_id", ""), ("instrument", "KQ.m@SHFE.ag"), ("target_close", "2026-12-02T00:00:00+00:00")]:
        bad = {**s, k: v}
        with pytest.raises(ValueError):
            check_scope(bad, now)


def test_typed_synthetic_qualification_has_no_source_dataset_or_market_authorization(validation):
    episode, compiler = qualification_fixture(validation, instrument="SHFE.AG2612")
    assert episode.episode_id == "SYNTHETIC_QUALIFICATION_ONLY"
    assert episode.tradable is False and episode.future_result_present is False
    assert compiler["observation_evidence"]["publication_allowed"] is False
    assert len(compiler["observation_evidence"]["synthetic_rows"]) == 40


def test_real_qualified_contract_path_requires_actual_complete_receipt_not_status_dict(validation):
    seen = []
    adapter = SimpleNamespace(
        profile_payload=lambda: {"contract": "test-contract"},
        config={"validation_config": validation.to_dict(), "instrument": "SHFE.AG2612"},
    )
    record = qualify_research_profile(
        adapter,
        {},
        native_transport(
            {
                "status": "DECLINE_NO_SUPPORTED_HYPOTHESIS",
                "reason": "Synthetic task has no market support",
                "hypotheses": [],
            },
            seen,
        ),
    )
    assert len(seen) == 1 and record["qualification"]["status"] == "COMPLETED"
    assert record["scope"] == "SYNTHETIC_QUALIFICATION_ONLY" and not record["publication_allowed"]
    assert record["qualification"]["request_sha256"] == digest(seen[0])
    assert record["qualification"]["receipt"]["request_sha256"] == digest(seen[0])
    assert json.loads(seen[0]["input"])["observation_evidence"]["known_negative_evidence"] == []


def test_failed_or_nullable_usage_never_creates_qualification(validation):
    adapter = SimpleNamespace(
        profile_payload=lambda: {"contract": "test-contract"},
        config={"validation_config": validation.to_dict(), "instrument": "SHFE.AG2612"},
    )

    def failed(request):
        return {"status": "failed", "usage": None, "final_texts": []}

    with pytest.raises(Exception):
        qualify_research_profile(adapter, {}, failed)


def test_immutable_artifacts_identical_retry_only(tmp_path):
    p = tmp_path / "artifact.json"
    immutable_json(p, {"a": 1})
    immutable_json(p, {"a": 1})
    with pytest.raises(ValueError, match="IMMUTABLE"):
        immutable_json(p, {"a": 2})


def test_roots_cannot_depend_on_donor_or_external_checkout(tmp_path):
    with pytest.raises(ValueError, match="REPOSITORY_OWNED"):
        InstalledRefreshPorts(None, {"source_root": str(tmp_path), "artifact_root": str(tmp_path)})


def test_rights_preflight_happens_before_profile_or_credentials(tmp_path, monkeypatch):
    from futures_agent_os.adapters import tqsdk_research_bars

    root = Path(__file__).resolve().parents[2]
    grant = tmp_path / "grant.json"
    grant.write_text("{}")
    adapter = InstalledRefreshPorts(
        None,
        {
            "source_root": str(root / ".runtime/test-refresh"),
            "artifact_root": str(root / ".runtime/test-refresh-artifacts"),
            "enabled": True,
            "real_routing_enabled": False,
            "grant_file": str(grant),
            "instrument": "SHFE.AG2612",
        },
    )

    def denied(*a, **kwargs):
        raise ValueError("rights denied")

    monkeypatch.setattr(tqsdk_research_bars, "validate_grant", denied)
    monkeypatch.setattr(adapter, "qualification", lambda *a: pytest.fail("profile touched before rights"))
    with pytest.raises(ValueError, match="rights denied"):
        adapter.preflight(None, datetime(2026, 11, 6, tzinfo=UTC))


def test_native_request_keeps_all_negative_refs_and_rejects_size_before_call(validation, monkeypatch):

    ep, compiler = qualification_fixture(validation, instrument="SHFE.AG2612")
    adapter = object.__new__(InstalledRefreshPorts)
    adapter.config = {"max_input_bytes": 100000}
    monkeypatch.setattr(adapter, "episode", lambda stage: SimpleNamespace(contract=ep, config=validation))
    negatives = [{"ref": str(i), "verdict": "REJECT", "scope": {"instrument": "SHFE.AG2612"}} for i in range(121)]
    compiler["observation_evidence"]["known_negative_evidence"] = negatives
    stage = {
        "criterion_policy": compiler["criterion_policy"],
        "advisory_horizon": compiler["advisory_horizon"],
        "observation_evidence": compiler["observation_evidence"],
    }
    request = adapter.native_request(stage)
    assert request["max_output_tokens"] == 50_000
    assert request["model_budget_policy"]["max_total_tokens"] == 50_000
    assert json.loads(request["input"])["observation_evidence"]["known_negative_evidence"] == negatives
    adapter.config["max_input_bytes"] = 10
    with pytest.raises(ValueError, match="INPUT_BUDGET"):
        adapter.native_request(stage)


def test_qualification_record_rejects_missing_actual_observation_and_wrong_scope(tmp_path, monkeypatch):
    adapter = object.__new__(InstalledRefreshPorts)
    profile = {"contract": "task", "criterion_policy": "v2"}
    adapter.config = {
        "qualification_file": str(tmp_path / "q.json"),
        "account_id": "actual",
        "activation_file": str(tmp_path / "activation.json"),
    }
    monkeypatch.setattr(adapter, "profile_payload", lambda: profile)
    (tmp_path / "activation.json").write_text("{}")
    (tmp_path / "q.json").write_text(
        json.dumps({"profile": profile, "qualification": {"status": "COMPLETED"}, "activation": {}})
    )
    with pytest.raises(ValueError):
        adapter.qualification(datetime.now(UTC))


def test_reviewed_manual_unknown_import_does_not_claim_worker_qualification(tmp_path):
    scope = {
        k: k
        for k in (
            "account_id",
            "decision_scope",
            "strategy_ref",
            "instrument",
            "last_completed_close",
            "target_close",
            "criterion_policy",
        )
    }
    scope.update(last_completed_close="2026-11-05T07:00:00Z", target_close="2026-11-06T07:00:00Z")
    cp = {"outcome": {"status": "UNKNOWN"}, "attempts": [{"status": "FAILED", "usage": "UNKNOWN"}]}
    p = tmp_path / "cp.json"
    immutable_json(p, cp)
    import hashlib

    manual = {
        "reviewed": True,
        "window_key": window_key(scope),
        "criterion_policy": scope["criterion_policy"],
        "qualification_claim": False,
        "independent_review_ref": "review:actualfailure",
        "original_task_contract_sha256": "source-contract-original",
        "immutable_files": [{"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}],
        "checkpoint_file": str(p),
        "checkpoint_sha256": digest(cp),
        "original_request_ref": "request:original",
        "original_receipt_ref": "receipt:failed",
    }
    adapter = object.__new__(InstalledRefreshPorts)
    imported = adapter.manual_verify(scope, manual)
    assert imported["outcome"]["status"] == "UNKNOWN"
    assert imported["manual_import_provenance"]["qualification_claim"] is False
    manual["prior_attempts"] = [{"ref": "failed-original"}]
    with pytest.raises(ValueError, match="TECHNICAL_REPLAY_GATE"):
        adapter.manual_verify(scope, manual)
    manual["technical_wire_repair_replay_gate_ref"] = "review:one-explicit-repair-replay"
    assert (
        adapter.manual_verify(scope, manual)["manual_import_provenance"]["prior_attempts"] == manual["prior_attempts"]
    )


def test_window_timestamp_format_does_not_create_new_budget():
    scope = {k: k for k in ("account_id", "decision_scope", "strategy_ref", "instrument", "criterion_policy")}
    a = {**scope, "last_completed_close": "2026-11-05T07:00:00Z", "target_close": "2026-11-06T07:00:00+00:00"}
    b = {**scope, "last_completed_close": "2026-11-05T15:00:00+08:00", "target_close": "2026-11-06T15:00:00+08:00"}
    assert window_key(a) == window_key(b)


def test_synthetic_failed_attempt_preserves_request_raw_observation_and_failure(validation, tmp_path):
    adapter = SimpleNamespace(
        profile_payload=lambda: {"contract": "test"},
        config={"validation_config": validation.to_dict(), "instrument": "SHFE.AG2612"},
    )
    response = {
        "status": "failed",
        "usage": None,
        "final_texts": [],
        "provider_failure": {"code": "invalid_json_schema", "http_status": 400},
    }
    directory = tmp_path / "new-attempt"
    with pytest.raises(Exception):
        qualify_research_profile(adapter, {}, lambda req: response, attempt_dir=directory)
    assert json.loads((directory / "started.json").read_text())["status"] == "STARTED"
    assert (directory / "request.json").exists()
    assert json.loads((directory / "passive-observation.json").read_text()) == response
    failure = json.loads((directory / "failed.json").read_text())
    assert failure["model_call_started"] and failure["observation_recorded"]
    assert "message" not in failure
    with pytest.raises(FileExistsError):
        qualify_research_profile(adapter, {}, lambda req: pytest.fail("duplicate call"), attempt_dir=directory)


def test_qualification_profile_changed_during_call_is_preserved_failure(validation, tmp_path):
    profile = {"contract": "test"}
    adapter = SimpleNamespace(
        profile_payload=lambda: dict(profile),
        config={"validation_config": validation.to_dict(), "instrument": "SHFE.AG2612"},
    )
    response = native_transport(
        {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "reason": "synthetic", "hypotheses": []}, []
    )

    def changed(req):
        result = response(req)
        profile["source"] = "changed"
        return result

    with pytest.raises(ValueError, match="PROFILE_CHANGED"):
        qualify_research_profile(adapter, {}, changed, attempt_dir=tmp_path / "attempt")
    assert (tmp_path / "attempt/failed.json").exists()
    assert not (tmp_path / "attempt/completed.json").exists()


def test_database_file_parser_reads_only_one_literal_value_no_expansion(tmp_path):
    from run_arch008_research_refresh import database_url_file

    p = tmp_path / "private.env"
    p.write_text('UNRELATED=ignored\nFAO_DATABASE_URL="literal-dollar-$VALUE"\n')
    assert database_url_file(p) == "literal-dollar-$VALUE"
    p.write_text("FAO_DATABASE_URL=one\nFAO_DATABASE_URL=two\n")
    with pytest.raises(ValueError):
        database_url_file(p)


def test_actual_adapter_failed_model_turn_preserves_private_evidence(validation, tmp_path, monkeypatch):
    import futures_agent_os.adapters.codex_app_server as provider

    ep, compiler = qualification_fixture(validation, instrument="SHFE.AG2612")
    adapter = object.__new__(InstalledRefreshPorts)
    adapter.config = {"max_input_bytes": 100000, "runner": "fixture-no-process"}
    monkeypatch.setattr(adapter, "episode", lambda stage: SimpleNamespace(contract=ep, config=validation))
    failed = {
        "status": "failed",
        "usage": None,
        "final_texts": [],
        "provider_failure": {"code": "invalid_json_schema", "http_status": 400},
    }
    monkeypatch.setattr(provider, "OfficialCodexAppServerTransport", lambda **kw: lambda req: failed)
    stage = {
        "path": str(tmp_path / "stage.json"),
        "criterion_policy": compiler["criterion_policy"],
        "advisory_horizon": compiler["advisory_horizon"],
        "observation_evidence": compiler["observation_evidence"],
    }
    scope = {k: k for k in ("account_id", "decision_scope", "strategy_ref", "instrument", "criterion_policy")}
    scope.update(
        last_completed_close="2026-11-05T07:00:00Z",
        target_close="2026-11-06T07:00:00Z",
        profile_sha256="profile",
        reservation_sha256="reserved",
    )
    with pytest.raises(Exception):
        adapter.originate(stage, scope)
    directory = tmp_path / "origination-attempt"
    assert (directory / "reservation.json").exists() and (directory / "request.json").exists()
    assert json.loads((directory / "passive-observation.json").read_text()) == failed
    assert json.loads((directory / "failed.json").read_text())["status"] == "UNKNOWN"
    assert not (tmp_path / "native-outcome.json").exists()


def test_actual_adapter_recovers_complete_immutable_outcome_without_another_call(validation, tmp_path, monkeypatch):
    import futures_agent_os.adapters.codex_app_server as provider

    ep, compiler = qualification_fixture(validation, instrument="SHFE.AG2612")
    adapter = object.__new__(InstalledRefreshPorts)
    adapter.config = {"max_input_bytes": 100000, "runner": "fixture-no-process"}
    monkeypatch.setattr(adapter, "episode", lambda stage: SimpleNamespace(contract=ep, config=validation))
    profile = {"contract": "fixture"}
    ph = digest(profile)
    monkeypatch.setattr(adapter, "profile_payload", lambda: profile)
    calls = []
    response = native_transport(
        {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "reason": "synthetic only", "hypotheses": []}, calls
    )
    monkeypatch.setattr(provider, "OfficialCodexAppServerTransport", lambda **kw: response)
    stage = {
        "path": str(tmp_path / "stage.json"),
        "criterion_policy": compiler["criterion_policy"],
        "advisory_horizon": compiler["advisory_horizon"],
        "observation_evidence": compiler["observation_evidence"],
    }
    immutable_json(stage["path"], stage)
    scope = {k: k for k in ("account_id", "decision_scope", "strategy_ref", "instrument", "criterion_policy")}
    scope.update(last_completed_close="2026-11-05T07:00:00Z", target_close="2026-11-06T07:00:00Z", profile_sha256=ph)
    cp = {"source": {}, "stage": stage, "qualified_profile_sha256": ph}
    ih = digest(cp)
    outcome = adapter.originate(stage, {**scope, "reservation_sha256": ih})
    job = {"input_sha256": ih, "job_key": window_key(scope)}
    assert adapter.recover(cp, job) == outcome and len(calls) == 1
    assert adapter.recover({**cp, "source": {"changed": True}}, job) is None


def test_nonpilot_refresh_qualification_keeps_exact_configured_activation_scope(validation, tmp_path, monkeypatch):
    from futures_agent_os.research_experiment.current_ag_daily import CURRENT_POLICY

    now = datetime(2026, 11, 6, tzinfo=UTC)
    profile = {"contract": "nonpilot-qualification-test", "criterion_policy": CURRENT_POLICY}
    adapter = object.__new__(InstalledRefreshPorts)
    adapter.config = {
        "validation_config": validation.to_dict(),
        "qualification_file": str(tmp_path / "qualification.json"),
        "activation_file": str(tmp_path / "activation.json"),
        "account_id": "configured-research-account",
        "instrument": "DCE.P2701",
        "strategy_ref": "grok-bot-discretionary-v1",
        "decision_scope": "configured-p-simulation",
    }
    monkeypatch.setattr(adapter, "profile_payload", lambda: profile)
    record = qualify_research_profile(
        adapter,
        {},
        native_transport(
            {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "reason": "Synthetic only", "hypotheses": []}, []
        ),
    )
    Path(adapter.config["qualification_file"]).write_text(json.dumps(record))
    activation = {
        "status": "ACTIVE",
        "profile_sha256": digest(profile),
        "scope": "RESEARCH_ONLY_NO_EXECUTION_AUTHORITY",
        **{key: adapter.config[key] for key in ("account_id", "instrument", "strategy_ref", "decision_scope")},
        "criterion_policy": CURRENT_POLICY,
        "policy_revision_reviewed": True,
        "active_from": (now - timedelta(days=1)).isoformat(),
        "active_until": (now + timedelta(days=1)).isoformat(),
    }
    activation_path = Path(adapter.config["activation_file"])
    activation_path.write_text(json.dumps(activation))
    assert adapter.qualification(now) == digest(profile)
    for key in ("account_id", "instrument", "strategy_ref", "decision_scope"):
        activation_path.write_text(json.dumps({**activation, key: "different"}))
        with pytest.raises(ValueError, match="EXACT_SEPARATE_RESEARCH_QUALIFICATION_REQUIRED"):
            adapter.qualification(now)
