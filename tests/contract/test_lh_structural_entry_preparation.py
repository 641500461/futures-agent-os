"""Preparation cannot install the opt-in policy or broaden authority."""

import importlib.util
import json
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("prepare_lh_entry", ROOT / "scripts/prepare_lh_structural_entry.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_installed_destination_and_wrong_scope_rejected_before_write(tmp_path):
    config = {
        "real_routing_enabled": False,
        "decision_scope": "main-lh-i-simulation",
        "strategy_ref": "grok-bot-discretionary-v1",
        "instruments": ["DCE.LH2701", "DCE.I2701"],
    }
    for key, name in [
        ("execution_policy", "execution-policy.json"),
        ("expert_registry", "experts.json"),
        ("full_phase_registry", "full.json"),
    ]:
        config[key] = str(tmp_path / name)
        (tmp_path / name).write_text("{}")
    installed = tmp_path / "installed.json"
    installed.write_text(json.dumps(config))
    before = installed.read_bytes()
    with pytest.raises(ValueError, match="MUST_NOT_OVERWRITE"):
        module.prepare(installed, tmp_path, "review:example")
    assert installed.read_bytes() == before
    config["real_routing_enabled"] = True
    installed.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="EXACT_LH_I_SIMULATION_SCOPE"):
        module.prepare(installed, tmp_path / "candidate", "review:example")
    assert not (tmp_path / "candidate").exists()


def test_candidate_preserves_authority_and_iron_binding(tmp_path, monkeypatch):
    installed_dir = tmp_path / "installed"
    installed_dir.mkdir()
    cfg = {
        "real_routing_enabled": False,
        "decision_scope": "main-lh-i-simulation",
        "strategy_ref": "grok-bot-discretionary-v1",
        "instruments": ["DCE.LH2701", "DCE.I2701"],
        "binding_version": 13,
        "qualified_run_versions": ["old"],
        "mandate_id": "unchanged",
    }
    contract = {
        "strategy_ref": cfg["strategy_ref"],
        "strategy_version": "old",
        "horizon": "intraday",
        "instrument": "DCE.LH2701",
        "decision_scope": cfg["decision_scope"],
        "hypothesis_ref": "old-hypothesis",
        "qualification_ref": "old-review",
        "source": "quotes",
        "purpose": "CURRENT_SIMULATION_PROPOSAL_ANALYSIS_ONLY",
        "requires_regime": False,
        "requires_research": False,
        "requirements": [{"field": "quotes", "duration_seconds": 60, "min_samples": 2, "max_age_seconds": 90}],
    }
    iron = {**contract, "instrument": "DCE.I2701"}
    policy = {"strategy_data_contracts": [contract, iron], "execution_authority": False}
    for key, name, value in [
        ("execution_policy", "execution-policy.json", policy),
        ("expert_registry", "experts.json", {"profiles": {"unchanged": {}}, "activation": {"old": True}}),
        ("full_phase_registry", "full.json", {"profiles": {"unchanged": {}}, "activation": {"old": True}}),
    ]:
        cfg[key] = str(installed_dir / name)
        (installed_dir / name).write_text(json.dumps(value))
    installed = installed_dir / "installed.json"
    installed.write_text(json.dumps(cfg))
    before = {p: p.read_bytes() for p in installed_dir.iterdir()}
    monkeypatch.setattr(module, "runtime_versions", lambda *args: "new-qualified-bundle")
    out = tmp_path / "candidate"
    result = module.prepare(installed, out, "review:new-data-contract")
    assert all(p.read_bytes() == value for p, value in before.items())
    new_policy = json.loads((out / "execution-policy.json").read_text())
    assert new_policy["strategy_data_contracts"][:2] == [contract, iron]
    assert len(new_policy["strategy_data_contracts"]) == 3
    new_cfg = json.loads((out / "installed.json").read_text())
    assert new_cfg["mandate_id"] == cfg["mandate_id"]
    assert new_cfg["strategy_ref"] == cfg["strategy_ref"]
    assert new_cfg["binding_version"] == 14
    assert result["state"] == "INACTIVE_CANDIDATE_NOT_APPROVED_FOR_INSTALL"
    assert result["sql_writes"] == result["process_actions"] == result["model_calls"] == 0
    assert "activation" not in json.loads((out / "experts.json").read_text())
