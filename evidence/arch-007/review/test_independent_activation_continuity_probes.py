"""Independent disposable PostgreSQL + actual CLI future-time probes. Never production."""
# ruff: noqa: F811 -- pytest fixture imports intentionally share test argument names.

import json
import os
import runpy
import sys
from pathlib import Path
from datetime import datetime, timedelta
from dataclasses import replace
import pytest
from sqlalchemy import text
from test_arch_007_scoped_activation_postgresql import installed  # noqa:F401
from test_arch_007_producer_postgresql import setup, owner_setup, simulation_db  # noqa:F401
from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff, continuous_activation
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry
from futures_agent_os.shared_kernel import RecordedAt


def rows(db):
    with db.connect() as c:
        return {
            t: c.execute(text("select jsonb_agg(to_jsonb(r)) from fao." + t + " r")).scalar_one()
            for t in [
                "simulation_autonomy_mandate",
                "autonomy_mode_binding",
                "arch_producer_binding",
                "risk_budget_authority",
                "autonomy_health_permit",
                "grok_simulation_account",
                "grok_operator_control",
            ]
        }


def test_actual_both_clis_all14_after24h_and_week_until_exact_cutoff(installed, tmp_path, monkeypatch):
    db, cfg, path, _, bundle, now, until = installed
    before = rows(db)
    targets = {}
    for kind, slug in [("expert_registry", "experts"), ("full_phase_registry", "full_phase")]:
        target = tmp_path / (slug + "-reviewed-candidate.json")
        original = json.loads(Path(cfg[kind]).read_text())
        target.write_text(json.dumps(original))
        script = Path("scripts/manage_arch_" + slug + ".py")
        main = runpy.run_path(str(script))["main"]
        argv = [
            str(script),
            "activate",
            "--registry",
            str(target),
            "--account-id",
            cfg["account_id"],
            "--decision-scope",
            cfg["decision_scope"],
            "--active-until",
            until.isoformat(),
            "--installed-runtime",
            str(path),
            "--database-url",
            os.environ["FAO_DATABASE_URL"],
        ]
        if kind == "full_phase_registry":
            argv += ["--strategy-ref", cfg["strategy_ref"]]
        monkeypatch.setattr(sys, "argv", argv)
        assert main() == 0
        current = json.loads(target.read_text())
        assert current["profiles"] == original["profiles"]
        assert current["activation"]["installed_authority"]["binding_id"] == cfg["binding_id"]
        targets[kind] = (target, current)
    assert rows(db) == before
    for at in [now + timedelta(days=1, microseconds=1), now + timedelta(days=7), until - timedelta(microseconds=1)]:
        for kind, (target, root) in targets.items():
            for role in root["profiles"]:
                if kind == "expert_registry":
                    ExpertRegistry(target).resolve(
                        role, {"account_id": cfg["account_id"], "decision_scope": cfg["decision_scope"]}, at
                    )
                else:
                    FullPhaseRegistry(target).resolve(
                        role,
                        account_id=cfg["account_id"],
                        decision_scope=cfg["decision_scope"],
                        strategy_ref=cfg["strategy_ref"],
                        now=at,
                    )
    for kind, (target, root) in targets.items():
        for role in root["profiles"]:
            with pytest.raises(ValueError, match="activation"):
                if kind == "expert_registry":
                    ExpertRegistry(target).resolve(
                        role, {"account_id": cfg["account_id"], "decision_scope": cfg["decision_scope"]}, until
                    )
                else:
                    FullPhaseRegistry(target).resolve(
                        role,
                        account_id=cfg["account_id"],
                        decision_scope=cfg["decision_scope"],
                        strategy_ref=cfg["strategy_ref"],
                        now=until,
                    )
    assert rows(db) == before


@pytest.mark.parametrize("which", ["mandate", "binding"])
def test_valid_earlier_either_authority_expiry_is_hard_cap(installed, setup, which):
    db, cfg, _, _, bundle, now, until = installed
    shorter = now + timedelta(days=5)
    if which == "mandate":
        with db.connect() as c:
            created = c.execute(
                text("select created_at from fao.simulation_autonomy_mandate where mandate_id=:id"),
                {"id": cfg["mandate_id"]},
            ).scalar_one()
        m = replace(
            setup[3][0].mandate,
            recorded_at=RecordedAt.from_datetime(created),
            expires_at=RecordedAt.from_datetime(shorter),
        )
        with db.begin() as c:
            c.execute(
                text(
                    "update fao.simulation_autonomy_mandate set expires_at=:at,authority_sha256=:sha where mandate_id=:id"
                ),
                {"at": shorter, "sha": m.authorization_hash, "id": cfg["mandate_id"]},
            )
    else:
        with db.connect() as c:
            created = c.execute(
                text("select recorded_at from fao.autonomy_mode_binding where binding_id=:id"),
                {"id": cfg["binding_id"]},
            ).scalar_one()
        b = replace(
            setup[3][0].binding,
            recorded_at=RecordedAt.from_datetime(created),
            expires_at=RecordedAt.from_datetime(shorter),
            run_versions_hash=bundle,
        )
        with db.begin() as c:
            c.execute(
                text("update fao.autonomy_mode_binding set expires_at=:at,binding_sha256=:sha where binding_id=:id"),
                {"at": shorter, "sha": b.binding_hash, "id": cfg["binding_id"]},
            )
    before = rows(db)
    with db.connect() as c:
        c.execute(text("set transaction read only"))
        with pytest.raises(ValueError, match="EXCEEDS_AUTHORITY_CUTOFF"):
            authority_cutoff(c, cfg, until, now, bundle)
        assert datetime.fromisoformat(authority_cutoff(c, cfg, shorter, now, bundle)["authority_expires_at"]) == shorter
    assert rows(db) == before


@pytest.mark.parametrize(
    "case", ["mandate_revoked", "mode_revoked", "mode_version", "account", "uninstalled_scope", "producer_config"]
)
def test_current_authority_scope_versions_cannot_be_bypassed(installed, case):
    db, cfg, _, _, bundle, now, until = installed
    if case == "mandate_revoked":
        with db.begin() as c:
            c.execute(
                text(
                    "update fao.simulation_autonomy_mandate set status='REVOKED',revocation_reason='independent-test:revoked' where mandate_id=:id"
                ),
                {"id": cfg["mandate_id"]},
            )
    elif case == "mode_revoked":
        with db.begin() as c:
            c.execute(
                text("update fao.autonomy_mode_binding set binding_status='SUPERSEDED' where binding_id=:id"),
                {"id": cfg["binding_id"]},
            )
    elif case == "mode_version":
        cfg["binding_version"] = 2
    elif case == "account":
        cfg["account_id"] = "simulation_account_00000000-0000-7000-8000-000000000099"
    elif case == "uninstalled_scope":
        cfg["decision_scope"] = "not-installed"
    else:
        cfg["config_version"] = "not-current"
    before = rows(db)
    with db.connect() as c:
        c.execute(text("set transaction read only"))
        with pytest.raises(ValueError):
            authority_cutoff(c, cfg, until, now, bundle)
    assert rows(db) == before


def test_invalid_kind_and_changed_candidate_profile_are_refused(installed):
    _, cfg, path, p, _, now, until = installed
    original = json.loads(p.read_text())
    kwargs = {
        "active_until": until.isoformat(),
        "installed_runtime": path,
        "database_url": os.environ["FAO_DATABASE_URL"],
        "registry": original,
        "account_id": cfg["account_id"],
        "decision_scope": cfg["decision_scope"],
        "strategy_ref": None,
        "now": now,
    }
    with pytest.raises(ValueError, match="KIND"):
        continuous_activation(kind="unrecognized", **kwargs)
    changed = json.loads(p.read_text())
    changed["profiles"]["main_select"]["config"]["revision"] += 1
    with pytest.raises(ValueError, match="CANDIDATE_PROFILES_NOT_INSTALLED"):
        continuous_activation(kind="expert", **{**kwargs, "registry": changed})
