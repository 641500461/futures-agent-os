"""Isolated guard tests for ROOT replacement operations; no production action."""

from pathlib import Path
import importlib.util
from datetime import datetime, UTC
import pytest

ROOT = Path(__file__).parents[4]
spec = importlib.util.spec_from_file_location(
    "replacement_ops", ROOT / ".runtime/arch008-research-inputs/provider-environment-v4/replacement/ops_helper.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def snap():
    return {
        "database": "fao_grok_simulation",
        "read_only": "on",
        "control": {"paused": True, "stop_fence_present": True},
        "tables": {"grok_simulation_lot": [], "grok_simulation_order": []},
        "producer": [{"generation": 15, "state": "PAUSED_NEW_OPEN", "config_version": "new-config"}],
        "service_inventory": {"jobs": [{"proven_absent": True} for _ in range(4)], "matching_processes": []},
        "agent_checkpoint.research_refresh_job": [{"state": "UNKNOWN", "model_reserved_at": datetime.now(UTC)}],
        "fao.research_bar_publication": [{"original_source_only": True}],
        "agent_shadow.research_proposal": [],
        "agent_shadow.research_proposal_experiment": [],
    }


def test_replacement_guard_keeps_pause_flat_fence_cas_and_unknown_before_any_write(monkeypatch):
    cfg = {"config_version": "new-config", "qualified_run_versions": ["new-bundle"]}
    monkeypatch.setattr(m, "verify_sources_and_profiles", lambda: cfg)
    with pytest.raises(ValueError, match="ACTUAL_CAS"):
        m.guard_after_apply(snap(), None)
    with pytest.raises(ValueError, match="CAS"):
        m.guard_after_apply(snap(), 14)
    for key in ("paused", "stop_fence_present"):
        value = snap()
        value["control"][key] = False
        with pytest.raises(ValueError, match="PAUSE_FENCE"):
            m.guard_after_apply(value, 15)
    value = snap()
    value["tables"]["grok_simulation_lot"] = [{"fixture": "held"}]
    with pytest.raises(ValueError, match="FLAT"):
        m.guard_after_apply(value, 15)
    value = snap()
    value["agent_checkpoint.research_refresh_job"][0]["state"] = "PENDING_SOURCE"
    with pytest.raises(ValueError, match="UNKNOWN"):
        m.guard_after_apply(value, 15)
    value = snap()
    value["service_inventory"]["jobs"][3]["proven_absent"] = False
    with pytest.raises(ValueError, match="ALL_FOUR"):
        m.guard_after_apply(value, 15)
    value = snap()
    value["agent_shadow.research_proposal"] = [{"fixture": "unexpected"}]
    with pytest.raises(ValueError, match="SOURCE_ONLY"):
        m.guard_after_apply(value, 15)


def test_valid_guard_delegates_new_authority_validation_to_canonical_readonly_port(monkeypatch):
    from futures_agent_os.agent_orchestration import scoped_activation

    cfg = {
        "config_version": "new-config",
        "qualified_run_versions": ["new-bundle"],
        "mandate_id": "new-mandate",
        "binding_id": "new-binding",
    }
    monkeypatch.setattr(m, "verify_sources_and_profiles", lambda: cfg)
    observed = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql):
            observed.append(str(sql))

        def rollback(self):
            observed.append("ROLLBACK")

    class Engine:
        def connect(self):
            return Connection()

        def dispose(self):
            pass

    monkeypatch.setattr(m, "create_engine", lambda *args, **kwargs: Engine())
    monkeypatch.setattr(m.primitives, "database_url", lambda: "synthetic-no-connection")

    def canonical(connection, config, until, now, bundle):
        assert config is cfg and bundle == "new-bundle" and config["mandate_id"] == "new-mandate"
        return {"canonical_new_authority_checked": True}

    monkeypatch.setattr(scoped_activation, "authority_cutoff", canonical)
    actual, authority = m.guard_after_apply(snap(), 15)
    assert actual is cfg and authority["canonical_new_authority_checked"] is True
    assert "READ ONLY" in observed[0] and observed[-1] == "ROLLBACK"
