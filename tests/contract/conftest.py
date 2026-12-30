"""Inputs for the archived profile compatibility tests."""

import pytest


@pytest.fixture
def frozen_provider_home(tmp_path, monkeypatch):
    # Only the server names affect the disabled-tools policy. Retain the real
    # policy generation and compare its entire output with the frozen digests.
    home = tmp_path / "provider-home"
    home.mkdir()
    (home / "config.toml").write_text("[mcp_servers.rea]\n[mcp_servers.node_repl]\n[mcp_servers.computer-use]\n")
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home
