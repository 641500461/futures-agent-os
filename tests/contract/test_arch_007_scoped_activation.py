"""Existing temporary activation and continuous registry time semantics."""

import json
import runpy
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_arch_003_experts import registry as expert_fixture
from test_arch_007_full_phase import registry as full_fixture
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry


@pytest.mark.parametrize("kind", ["expert", "full"])
def test_temporary_minutes_still_bounded_and_default120(tmp_path, monkeypatch, kind):
    now = datetime.now(UTC)
    p = expert_fixture(tmp_path, now).path if kind == "expert" else full_fixture(tmp_path, now)
    script = "manage_arch_experts.py" if kind == "expert" else "manage_arch_full_phase.py"
    main = runpy.run_path(str(Path(__file__).parents[2] / "scripts" / script))["main"]
    argv = [script, "activate", "--registry", str(p), "--account-id", "isolated", "--decision-scope", "research"]
    if kind == "full":
        argv += ["--strategy-ref", "strategy:ag"]
    monkeypatch.setattr(sys, "argv", argv)
    assert main() == 0
    active = json.loads(p.read_text())["activation"]
    assert datetime.fromisoformat(active["active_until"]) - datetime.fromisoformat(active["active_from"]) == timedelta(
        minutes=120
    )
    monkeypatch.setattr(sys, "argv", argv + ["--active-minutes", "1441"])
    with pytest.raises(ValueError):
        main()
    monkeypatch.setattr(
        sys, "argv", argv + ["--active-minutes", "120", "--active-until", (now + timedelta(days=5)).isoformat()]
    )
    with pytest.raises(SystemExit):
        main()
    monkeypatch.setattr(sys, "argv", argv + ["--active-until", (now + timedelta(days=5)).isoformat()])
    with pytest.raises(ValueError, match="installed runtime"):
        main()


@pytest.mark.parametrize("kind", ["expert", "full"])
def test_registry_remains_applicable_after24h_then_expires(tmp_path, kind):
    now = datetime.now(UTC)
    p = expert_fixture(tmp_path, now).path if kind == "expert" else full_fixture(tmp_path, now)
    root = json.loads(p.read_text())
    until = now + timedelta(days=10)
    root["activation"]["active_until"] = until.isoformat()
    p.write_text(json.dumps(root))

    def resolve(at):
        if kind == "expert":
            return ExpertRegistry(p).resolve(
                "main_select", {"account_id": "isolated", "decision_scope": "research"}, at
            )
        return FullPhaseRegistry(p).resolve(
            "main_plan",
            account_id=root["activation"]["account_id"],
            decision_scope="ag-shadow",
            strategy_ref="strategy:ag",
            now=at,
        )

    resolve(now + timedelta(days=2))
    with pytest.raises(ValueError, match="activation"):
        resolve(until)


def test_continuous_rejects_unknown_registry_kind_before_io(tmp_path):
    from futures_agent_os.agent_orchestration.scoped_activation import continuous_activation

    with pytest.raises(ValueError, match="UNKNOWN_REGISTRY_KIND"):
        continuous_activation(
            active_until="2026-12-01T00:00:00+08:00",
            installed_runtime=tmp_path / "absent",
            database_url="unused",
            registry={},
            kind="unknown",
            account_id="unused",
            decision_scope="unused",
            strategy_ref=None,
            now=datetime.now(UTC),
        )


def standing_authority():
    return {
        "mode": "EXPLICIT_INSTALLED_STANDING_AUTHORITY",
        "authority_expires_at": None,
        "config_version": "config:current",
        "mandate_id": "mandate:current",
        "mandate_version": 1,
        "binding_id": "binding:current",
        "binding_version": 1,
        "run_versions_sha256": "a" * 64,
        "validated_at": datetime.now(UTC).isoformat(),
    }


@pytest.mark.parametrize("kind", ["expert", "full"])
def test_standing_registry_explicit_policy_provenance_and_qualification(tmp_path, kind):
    now = datetime.now(UTC)
    path = expert_fixture(tmp_path, now).path if kind == "expert" else full_fixture(tmp_path, now)
    root = json.loads(path.read_text())
    active = root["activation"]
    active.update(active_until=None, duration_policy="STANDING_SIMULATION", installed_authority=standing_authority())

    def resolve(at=now + timedelta(days=3650)):
        path.write_text(json.dumps(root))
        if kind == "expert":
            return ExpertRegistry(path).resolve("main_select", active, at)
        return FullPhaseRegistry(path).resolve(
            "main_plan",
            account_id=active["account_id"],
            decision_scope=active["decision_scope"],
            strategy_ref=active["strategy_ref"],
            now=at,
        )

    resolve()
    with pytest.raises(ValueError, match="activation"):
        resolve(now - timedelta(days=1))
    for key in ("duration_policy", "installed_authority"):
        saved = active.pop(key)
        with pytest.raises(ValueError, match="activation"):
            resolve()
        active[key] = saved
    for key, bad in [
        ("mode", "EXPLICIT_INSTALLED_AUTHORITY_CUTOFF"),
        ("authority_expires_at", now.isoformat()),
        ("binding_id", ""),
    ]:
        saved = active["installed_authority"][key]
        active["installed_authority"][key] = bad
        with pytest.raises(ValueError, match="activation"):
            resolve()
        active["installed_authority"][key] = saved
    saved = active.pop("active_until")
    with pytest.raises(KeyError):
        resolve()
    active["active_until"] = saved
    active["mode"] = "LIVE_TRADING"
    with pytest.raises(ValueError, match="activation"):
        resolve()
    active["mode"] = "SHADOW" if kind == "expert" else "SIMULATION_PROPOSAL_ONLY"
    role = "main_select" if kind == "expert" else "main_plan"
    root["profiles"][role]["qualification"]["profile_sha256"] = "b" * 64
    with pytest.raises((ValueError, RuntimeError)):
        resolve()


@pytest.mark.parametrize("kind", ["expert", "full"])
def test_standing_cli_explicit_sql_validation_and_exclusive_flags(tmp_path, monkeypatch, kind):
    from futures_agent_os.agent_orchestration import scoped_activation

    now = datetime.now(UTC)
    path = expert_fixture(tmp_path, now).path if kind == "expert" else full_fixture(tmp_path, now)
    script = "manage_arch_experts.py" if kind == "expert" else "manage_arch_full_phase.py"
    main = runpy.run_path(str(Path(__file__).parents[2] / "scripts" / script))["main"]
    active = json.loads(path.read_text())["activation"]
    argv = [
        script,
        "activate",
        "--registry",
        str(path),
        "--account-id",
        active["account_id"],
        "--decision-scope",
        active["decision_scope"],
        "--standing-authority",
    ]
    if kind == "full":
        argv += ["--strategy-ref", active["strategy_ref"]]
    before = path.read_text()
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(ValueError, match="installed runtime"):
        main()
    assert path.read_text() == before
    for flag, value in [("--active-minutes", "120"), ("--active-until", now.isoformat())]:
        monkeypatch.setattr(sys, "argv", argv + [flag, value])
        with pytest.raises(SystemExit):
            main()
    calls = []

    def validate(**kwargs):
        calls.append(kwargs)
        assert kwargs["active_until"] is None
        return None, standing_authority()

    monkeypatch.setattr(scoped_activation, "continuous_activation", validate)
    monkeypatch.setattr(
        sys, "argv", argv + ["--installed-runtime", str(tmp_path / "installed.json"), "--database-url", "isolated"]
    )
    assert main() == 0
    assert len(calls) == 1
    current = json.loads(path.read_text())
    assert current["activation"]["active_until"] is None
    assert current["activation"]["duration_policy"] == "STANDING_SIMULATION"
    assert current["profiles"] == json.loads(before)["profiles"]
    before = path.read_text()

    def reject(**kwargs):
        raise ValueError("ACTIVATION_STANDING_AUTHORITY_REQUIRED")

    monkeypatch.setattr(scoped_activation, "continuous_activation", reject)
    with pytest.raises(ValueError, match="STANDING_AUTHORITY_REQUIRED"):
        main()
    assert path.read_text() == before
