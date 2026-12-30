import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def installed_root(tmp_path):
    config = {
        "schema_version": "arch007-installed-runtime/2",
        "real_routing_enabled": False,
        "account_id": "simulation_account_00000000-0000-4000-8000-000000000001",
        "strategy_ref": "test-strategy",
        "decision_scope": "main-lh-i-simulation",
        "config_version": "test-release",
        "instrument": "DCE.LH2701",
        "instruments": ["DCE.LH2701", "DCE.I2701"],
    }
    runtime = tmp_path / ".runtime"
    (runtime / "maint004").mkdir(parents=True)
    (runtime / "maint004/installed.json").write_text(json.dumps(config))
    (runtime / "arch007-installed-runtime.json").write_text(
        json.dumps(dict(config, schema_version="arch007-installed-runtime/1", decision_scope="legacy-simulation"))
    )
    return tmp_path


def wrapper(installed_root):
    spec = importlib.util.spec_from_file_location(
        "candidate",
        Path(os.environ.get("FAO_INSTALLED_CHANNEL_TEST_PATH", ROOT / "scripts/arch007_installed_channel.py")),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = installed_root
    return module


def test_default_overview_uses_only_lh_i(installed_root, monkeypatch, capsys):
    import sqlalchemy
    import futures_agent_os.channel_gateway.lh_i_operator_overview as target

    calls = []

    class Engine:
        def dispose(self):
            calls.append("disposed")

    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url, **kw: calls.append(url) or Engine())
    monkeypatch.setattr(target, "overview", lambda engine, config: {"scope": config["decision_scope"]})
    assert wrapper(installed_root).main(["overview"]) == 0
    assert calls == ["postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp", "disposed"]
    assert json.loads(capsys.readouterr().out)["scope"] == "main-lh-i-simulation"


def test_overview_empty_scope_fails_before_database(installed_root, tmp_path, monkeypatch):
    import sqlalchemy

    config = json.loads((installed_root / ".runtime/maint004/installed.json").read_text())
    config["decision_scope"] = ""
    path = tmp_path / "installed.json"
    path.write_text(json.dumps(config))
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda *a, **k: pytest.fail("must not connect"))
    with pytest.raises(ValueError, match="EXACT_INSTALLED_SIMULATION_CONFIG_REQUIRED"):
        wrapper(installed_root).main(["--installed-runtime", str(path), "overview"])


def test_nonoverview_forwarding_unchanged(installed_root, monkeypatch):
    module = wrapper(installed_root)
    seen = []
    monkeypatch.setattr(module, "channel_main", lambda argv: seen.append(argv) or 0)
    assert module.main(["report", "--trading-date", "2026-11-12"]) == 0
    config = json.loads((installed_root / ".runtime/arch007-installed-runtime.json").read_text())
    for flag, value in [
        ("--database-url", "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp"),
        ("--account", config["account_id"]),
        ("--scope", config["decision_scope"]),
        ("--installed-config-version", config["config_version"]),
    ]:
        assert seen[0][seen[0].index(flag) + 1] == value
    assert seen[0][-3:] == ["report", "--trading-date", "2026-11-12"]
