"""Offline operation precondition checks; no installed database or files touched."""

from datetime import datetime, UTC, timedelta
import importlib.util
from pathlib import Path
import pytest

p = Path(__file__).parents[4] / ".runtime/arch008-research-inputs/operation_helper_research.py"
spec = importlib.util.spec_from_file_location("research_ops", p)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def safe():
    return {
        "database": "fao_grok_simulation",
        "read_only": "on",
        "control": {"paused": True, "stop_fence_present": True},
        "tables": {"grok_simulation_lot": [], "grok_simulation_order": []},
        "producer": [
            {
                "producer_id": "internal-main",
                "generation": 14,
                "state": "PAUSED_NEW_OPEN",
                "config_version": "candidate",
            }
        ],
        "service_inventory": {"jobs": [{"proven_absent": True} for _ in m.LABELS], "matching_processes": []},
        "mandates": [{"status": "ACTIVE", "expires_at": datetime.now(UTC) + timedelta(hours=1)}],
        "mode_bindings": [
            {
                "binding_status": "ACTIVE",
                "mode": "AUTONOMOUS_SIMULATION",
                "expires_at": datetime.now(UTC) + timedelta(hours=1),
            }
        ],
    }


def test_mutation_guard_requires_actual_cas_paused_flat_allfour_and_authority(monkeypatch):
    monkeypatch.setattr(m, "verify_frozen", lambda: None)
    m.guard(safe(), 14)
    with pytest.raises(ValueError, match="GENERATION"):
        m.guard(safe(), None)
    with pytest.raises(ValueError, match="CAS"):
        m.guard(safe(), 13)
    for key, value in [("paused", False), ("stop_fence_present", False)]:
        snap = safe()
        snap["control"][key] = value
        with pytest.raises(ValueError, match="PAUSE"):
            m.guard(snap, 14)
    snap = safe()
    snap["tables"]["grok_simulation_lot"] = [{"fixture": "held"}]
    with pytest.raises(ValueError, match="FLAT"):
        m.guard(snap, 14)
    snap = safe()
    snap["service_inventory"]["jobs"][-1]["proven_absent"] = False
    with pytest.raises(ValueError, match="ALL_FOUR"):
        m.guard(snap, 14)
    snap = safe()
    snap["mode_bindings"][0]["mode"] = "OBSERVE"
    with pytest.raises(ValueError, match="ACTIVE_SIMULATION_MODE"):
        m.guard(snap, 14)
