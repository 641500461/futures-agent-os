"""Actual read-only installed-authority bounds in a disposable PostgreSQL."""

import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from test_arch_007_producer_postgresql import setup, owner_setup, simulation_db, move  # noqa:F401
from test_arch_003_experts import registry as expert_fixture
from test_arch_007_full_phase import registry as full_fixture
from futures_agent_os.agent_orchestration.scoped_activation import continuous_activation, authority_cutoff
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.shared_kernel import RecordedAt

pytestmark = pytest.mark.skipif(
    "fao_arch007_shadow_" not in os.environ.get("FAO_DATABASE_URL", ""),
    reason="dedicated disposable PostgreSQL required",
)


@pytest.fixture
def installed(setup, tmp_path):  # noqa:F811
    db, _, intent, current, _ = setup
    now = datetime.now(UTC)
    until = now + timedelta(days=20)
    experts = expert_fixture(tmp_path, now).path
    full = full_fixture(tmp_path, now)
    policy = tmp_path / "policy.json"
    policy.write_text("{}")
    bundle = runtime_versions(experts, full, policy)
    m = replace(
        current[0].mandate,
        recorded_at=RecordedAt.from_datetime(now - timedelta(seconds=1)),
        expires_at=RecordedAt.from_datetime(until),
    )
    b = replace(current[0].binding, recorded_at=m.recorded_at, expires_at=m.expires_at, run_versions_hash=bundle)
    with db.begin() as c:
        c.execute(
            text(
                "UPDATE fao.simulation_autonomy_mandate SET environment='sim_prod',created_at=:created,expires_at=:until,authority_sha256=:hash WHERE mandate_id=:id"
            ),
            {"created": m.recorded_at.value, "until": until, "hash": m.authorization_hash, "id": m.mandate_id.value},
        )
        c.execute(
            text(
                "UPDATE fao.autonomy_mode_binding SET recorded_at=:created,expires_at=:until,run_versions_sha256=:bundle,binding_sha256=:hash WHERE binding_id=:id"
            ),
            {
                "created": b.recorded_at.value,
                "until": until,
                "bundle": bundle,
                "hash": b.binding_hash,
                "id": b.binding_id.value,
            },
        )
    move(db, intent, config="installed", state="PAUSED_NEW_OPEN")
    cfg = {
        "schema_version": "arch007-installed-runtime/1",
        "real_routing_enabled": False,
        "account_id": str(m.scope.simulation_account_id),
        "decision_scope": "test",
        "strategy_ref": "strategy:test",
        "instrument": m.scope.instruments[0],
        "config_version": "installed",
        "mandate_id": str(m.mandate_id.value),
        "mandate_version": 1,
        "binding_id": str(b.binding_id.value),
        "binding_version": 1,
        "qualified_run_versions": [bundle],
        "expert_registry": str(experts),
        "full_phase_registry": str(full),
        "execution_policy": str(policy),
    }
    path = tmp_path / "installed.json"
    path.write_text(json.dumps(cfg))
    return db, cfg, path, experts, bundle, now, until


def test_continuous_candidate_validates_all14_without_production_writes(installed):
    db, cfg, path, p, bundle, now, until = installed
    profiles = json.loads(p.read_text())
    cutoff, basis = continuous_activation(
        active_until=until.isoformat(),
        installed_runtime=path,
        database_url=os.environ["FAO_DATABASE_URL"],
        registry=profiles,
        kind="expert",
        account_id=cfg["account_id"],
        decision_scope="test",
        strategy_ref=None,
        now=now,
    )
    assert cutoff == until and basis["run_versions_sha256"] == bundle
    assert json.loads(p.read_text()) == profiles
    with db.connect() as c:
        c.execute(text("SET TRANSACTION READ ONLY"))
        assert c.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        assert authority_cutoff(c, cfg, until, now, bundle)["binding_id"] == cfg["binding_id"]


@pytest.mark.parametrize(
    "change,match",
    [
        ("expiry", "EXCEEDS"),
        ("scope", "PRODUCER_SCOPE"),
        ("strategy", "PRODUCER_SCOPE"),
        ("bundle", "BUNDLE"),
        ("version", "CANONICAL"),
        ("expired", "EXPIRED"),
        ("future", "EXPIRED"),
        ("hash", "TYPED"),
    ],
)
def test_authority_rejects_invalid_candidate_or_current_truth(installed, change, match):
    db, cfg, _, _, bundle, now, until = installed
    cutoff = until
    if change == "expiry":
        cutoff += timedelta(seconds=1)
    if change == "scope":
        cfg["decision_scope"] = "uninstalled"
    if change == "strategy":
        cfg["strategy_ref"] = "other"
    if change == "bundle":
        cfg["qualified_run_versions"] = ["other"]
    if change == "version":
        cfg["mandate_version"] = 2
    if change == "expired":
        now = until + timedelta(seconds=1)
    if change == "future":
        now -= timedelta(days=1)
    if change == "hash":
        with db.begin() as c:
            c.execute(
                text("UPDATE fao.autonomy_mode_binding SET binding_sha256=:hash WHERE binding_id=:id"),
                {"hash": "f" * 64, "id": cfg["binding_id"]},
            )
    with db.connect() as c:
        c.execute(text("SET TRANSACTION READ ONLY"))
        with pytest.raises(ValueError, match=match):
            authority_cutoff(c, cfg, cutoff, now, bundle)


@pytest.mark.parametrize("kind", ["expert", "full"])
def test_explicit_cli_candidate_resolves_after24h_and_cutoff_rejects(installed, tmp_path, monkeypatch, kind):
    import runpy
    import sys
    from pathlib import Path
    from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry
    from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry

    db, cfg, path, p, bundle, now, until = installed
    source = p if kind == "expert" else Path(cfg["full_phase_registry"])
    candidate = tmp_path / (kind + "-candidate.json")
    candidate.write_bytes(source.read_bytes())
    original = source.read_bytes()
    script = "manage_arch_experts.py" if kind == "expert" else "manage_arch_full_phase.py"
    argv = [
        script,
        "activate",
        "--registry",
        str(candidate),
        "--account-id",
        cfg["account_id"],
        "--decision-scope",
        "test",
        "--active-until",
        until.isoformat(),
        "--installed-runtime",
        str(path),
        "--database-url",
        os.environ["FAO_DATABASE_URL"],
    ]
    if kind == "full":
        argv += ["--strategy-ref", cfg["strategy_ref"]]
    monkeypatch.setattr(sys, "argv", argv)
    main = runpy.run_path(str(Path(__file__).parents[2] / "scripts" / script))["main"]
    assert main() == 0
    result = json.loads(candidate.read_text())
    assert result["profiles"] == json.loads(original)["profiles"]
    assert source.read_bytes() == original

    def resolve(at):
        if kind == "expert":
            return ExpertRegistry(candidate).resolve(
                "main_select", {"account_id": cfg["account_id"], "decision_scope": "test"}, at
            )
        return FullPhaseRegistry(candidate).resolve(
            "main_plan", account_id=cfg["account_id"], decision_scope="test", strategy_ref=cfg["strategy_ref"], now=at
        )

    resolve(now + timedelta(days=2))
    with pytest.raises(ValueError, match="activation"):
        resolve(until)


def test_continuous_rejects_candidate_profiles_not_installed(installed):
    _, cfg, path, p, _, now, until = installed
    root = json.loads(p.read_text())
    root["profiles"]["main_select"]["config"]["max_tokens"] += 1
    with pytest.raises(ValueError, match="PROFILES_NOT_INSTALLED"):
        continuous_activation(
            active_until=until.isoformat(),
            installed_runtime=path,
            database_url=os.environ["FAO_DATABASE_URL"],
            registry=root,
            kind="expert",
            account_id=cfg["account_id"],
            decision_scope="test",
            strategy_ref=None,
            now=now,
        )
