"""Delivery/learning wrappers do not mint or substitute a research hypothesis."""

import importlib.util
import json
import plistlib
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("arch007_daemon", ROOT / "scripts/run_arch007_learning_daemon.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_missing_exact_hypothesis_is_need_more_data(tmp_path):
    registry = tmp_path / "registrations.json"
    registry.write_text(json.dumps({"schema_version": "arch007-learning-bindings/1", "entries": []}))
    backend = module.ExactRegisteredBackend(None, registry)
    with pytest.raises(ValueError, match="NEED_MORE_DATA:NO_UNIQUE_REGISTERED_ORIGINAL_HYPOTHESIS"):
        backend._entry({"hypothesis_ref": "new-main-idea"})


def test_only_complete_original_binding_matches(tmp_path):
    binding = {
        "hypothesis_ref": "original",
        "strategy_ref": "same-strategy",
        "strategy_version": "v1",
        "scope": {"instrument": "SHFE.AG2612", "decision_scope": "ag"},
        "horizon": "intraday",
    }
    registry = tmp_path / "registrations.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "arch007-learning-bindings/1",
                "entries": [{"research_binding": binding, "registration": {"explicit": "registered"}}],
            }
        )
    )
    backend = module.ExactRegisteredBackend(None, registry)
    assert backend._entry(binding) == {"explicit": "registered"}
    for field in ("hypothesis_ref", "strategy_version", "horizon"):
        with pytest.raises(ValueError, match="NEED_MORE_DATA"):
            backend._entry({**binding, field: "different"})


def test_old_episode_without_main_binding_never_runs_template(tmp_path):
    with pytest.raises(ValueError, match="NEED_MORE_DATA:ORIGINAL_MAIN_BINDING_UNAVAILABLE"):
        module.ExactRegisteredBackend(None, tmp_path / "unused").prepare({"intent": {"request_key": "old:decision"}})


def test_launchd_workers_independent_and_bot_research_absent():
    for kind in ("learning", "delivery"):
        value = plistlib.loads((ROOT / f"examples/launchd/sg.fao.arch007.{kind}.plist").read_bytes())
        assert value["KeepAlive"] and value["ThrottleInterval"] >= 30
        joined = " ".join(value["ProgramArguments"])
        assert "Bot proposal" not in joined and "futures_workflow" not in joined
        assert "run_grok_simulation_service" not in joined
        assert "--installed-" in joined
    delivery = plistlib.loads((ROOT / "examples/launchd/sg.fao.arch007.delivery.plist").read_bytes())
    assert "8315d4a6-5a65-4035-9b0b-80bde801988f" in delivery["ProgramArguments"]


def test_installed_channel_wrapper_binds_reviewed_scope_and_blocks_owner_step(tmp_path, monkeypatch):
    spec2 = importlib.util.spec_from_file_location("arch007_installed", ROOT / "scripts/arch007_installed_channel.py")
    wrapper = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(wrapper)
    config = {
        "schema_version": "arch007-installed-runtime/1",
        "real_routing_enabled": False,
        "account_id": "simulation_account_00000000-0000-7ab7-8a7f-87706400befa",
        "decision_scope": "prod-ag2612-simulation",
        "strategy_ref": "grok-bot-discretionary-v1",
        "config_version": "reviewed:version",
    }
    path = tmp_path / "installed.json"
    path.write_text(json.dumps(config))
    seen = []
    monkeypatch.setattr(wrapper, "channel_main", lambda argv: seen.append(argv) or 0)
    assert wrapper.main(["--installed-runtime", str(path), "why", "--source-ref", "arch-intent:exact"]) == 0
    assert "reviewed:version" in seen[0] and "8315d4a6-5a65-4035-9b0b-80bde801988f" in seen[0]
    assert seen[0][1] == "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp"
    with pytest.raises(SystemExit):
        wrapper.main(["--installed-runtime", str(path), "owner-step"])
    config["decision_scope"] = "other"
    path.write_text(json.dumps(config))
    assert wrapper.main(["--installed-runtime", str(path), "status"]) == 0
    assert seen[-1][seen[-1].index("--scope") + 1] == "other"
