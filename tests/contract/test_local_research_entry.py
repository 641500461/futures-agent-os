from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from dataclasses import replace

import pytest

from futures_agent_os.shared_kernel import canonical_sha256
from test_mvp_r_validation_contracts import _suite, _config


def _entry(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    entry = importlib.import_module("run_restricted_research")
    monkeypatch.setattr(entry, "ROOT", tmp_path)
    monkeypatch.setattr(entry, "DATA_ROOT", tmp_path / "datasets")
    monkeypatch.setattr(entry, "MANIFEST_PATH", tmp_path / "manifest.json")
    manifest = SimpleNamespace(content_hash="sha256:" + "a" * 64)
    monkeypatch.setattr(entry, "_load_authorized_shfe", lambda: SimpleNamespace(manifest=manifest))
    item = {"episode_id": "shfe-test", "instrument": "SHFE.AG.DOMINANT_OI"}
    monkeypatch.setattr(entry, "_filtered_roster", lambda _: {"episodes": (item,), "content_sha256": "old"})
    return entry


def test_plan_digest_and_unique_runs(monkeypatch, tmp_path):
    entry = _entry(monkeypatch, tmp_path)
    a = entry.run(episode=None, limit=1, execute=False, model="model", effort="high")
    b = entry.run(episode=None, limit=1, execute=False, model="model", effort="high")
    assert a["run_id"] != b["run_id"]
    for path in (tmp_path / "evidence").rglob("roster.json"):
        payload = json.loads(path.read_text())
        digest = payload.pop("content_sha256")
        assert canonical_sha256(entry.runner._freeze(payload)) == digest


@pytest.mark.parametrize("limit", [0, -1, True])
def test_limit_rejected_before_data_access(monkeypatch, tmp_path, limit):
    entry = _entry(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        entry.run(episode=None, limit=limit, execute=False, model="model", effort="high")
    assert not (tmp_path / "evidence").exists()


def test_run_uses_corrected_semantics_and_records_failure(monkeypatch, tmp_path):
    entry = _entry(monkeypatch, tmp_path)
    runner = entry.runner
    originals = (runner.CORRECTION_V3, runner.CORRECTION_V5, runner.RUN_ROOT, runner._suite)

    def fail(roster):
        assert runner.CORRECTION_V3 and runner.CORRECTION_V5
        assert not runner.CORRECTION_V2
        raise RuntimeError("private transport text must not be recorded")

    monkeypatch.setattr(runner, "_issue_episodes", fail)
    with pytest.raises(RuntimeError):
        entry.run(episode=None, limit=1, execute=True, model="model", effort="high")
    assert originals == (runner.CORRECTION_V3, runner.CORRECTION_V5, runner.RUN_ROOT, runner._suite)
    path = next((tmp_path / "evidence").rglob("run.json"))
    assert json.loads(path.read_text())["status"] == "FAILED_CLOSED"
    assert "private transport" not in path.read_text()


def test_episode_outside_authorization_has_no_output(monkeypatch, tmp_path):
    entry = _entry(monkeypatch, tmp_path)
    with pytest.raises(ValueError):
        entry.run(episode="czce-test", limit=1, execute=False, model="model", effort="high")
    assert not (tmp_path / "evidence").exists()


def test_restricted_universe_cannot_weaken_formal_gate():
    suite = _suite(_config())
    with pytest.raises(ValueError):
        replace(suite, restricted_research_scope="true")
    with pytest.raises(ValueError):
        replace(suite, restricted_research_scope=True)


def test_expired_manifest_rejected_before_store_access(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    module = importlib.import_module("run_restricted_research")
    manifest_path = tmp_path / "manifest.json"
    manifest = {
        "status": "ACTIVE_RESEARCH_ONLY",
        "provider": "SHFE",
        "decision_or_execution_use": False,
        "real_money_or_order_routing": False,
        "review_expires_at": "2020-01-01T00:00:00Z",
    }
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(module, "MANIFEST_PATH", manifest_path)
    with pytest.raises(RuntimeError, match="expired"):
        module._load_authorized_shfe()


def test_artifact_check_failure_cannot_be_completed(monkeypatch, tmp_path):
    entry = _entry(monkeypatch, tmp_path)
    for name in ("research_agent_loop", "single_prompt_analyst"):
        (tmp_path / f"{name}.json").write_text("{}")
        (tmp_path / f"{name}.md").write_text("invalid brief")
    outcome = SimpleNamespace(
        complete=True,
        raw_tool_result_lineage=True,
        predicate_metric_binding=True,
        verdict_predicate_congruent=False,
        four_block_report=True,
        stopped_folds_invisible=True,
        treatment_view_bound=True,
        pre_experiment_critic_gate=False,
        critic_blocked_experiment=False,
    )
    monkeypatch.setattr(entry, "assess_correction_v5_episode", lambda **_: outcome)
    with pytest.raises(RuntimeError, match="artifact checks failed"):
        entry._verify_episode(tmp_path, {}, None)


def test_cli_research_defaults_match_observed_local_profile():
    from futures_agent_os.cli import build_parser

    args = build_parser().parse_args(["research"])
    assert (args.model, args.effort, args.provider) == ("gpt-5.6-terra", "high", "custom")
    assert args.timeout_seconds == 300
    assert not args.execute


def test_restricted_pair_rejects_other_instruments():
    with pytest.raises(ValueError, match="AG/CU"):
        replace(_suite(_config()), instrument_universe=("AG", "RB"), restricted_research_scope=True)


def test_empty_issue_cannot_complete(monkeypatch, tmp_path):
    entry = _entry(monkeypatch, tmp_path)
    monkeypatch.setattr(entry.runner, "_issue_episodes", lambda roster: ((), None, None))
    with pytest.raises(RuntimeError, match="issued episodes"):
        entry.run(episode=None, limit=1, execute=True, model="model", effort="high")
    assert json.loads(next(tmp_path.rglob("run.json")).read_text())["status"] == "FAILED_CLOSED"


def test_checked_run_keeps_current_budget_and_timeout(monkeypatch, tmp_path):
    entry = _entry(monkeypatch, tmp_path)
    item = SimpleNamespace(contract=SimpleNamespace(episode_id="shfe-test"))
    monkeypatch.setattr(entry.runner, "_issue_episodes", lambda roster: ((item,), None, None))
    monkeypatch.setattr(entry, "OfficialCodexAppServerTransport", lambda: None)
    monkeypatch.setattr(entry, "MvpR005ModelWorkloads", lambda transport: None)

    def execute(issued, config, port, workloads, *profiles):
        assert issued is item and len(profiles) == 3
        for profile in profiles:
            assert profile.expected_provider == "custom"
            assert profile.max_output_tokens == entry.CURRENT_TOTAL_TOKEN_CAP
            assert profile.timeout_seconds == 375

    monkeypatch.setattr(entry.runner, "_run_episode", execute)
    monkeypatch.setattr(entry, "_verify_episode", lambda path, raw, config: {"episode_id": raw["episode_id"]})
    result = entry.run(episode=None, limit=1, execute=True, model="model", effort="high", timeout_seconds=375)
    assert result["status"] == "COMPLETED"
    assert result["episode_checks"] == ({"episode_id": "shfe-test"},)
