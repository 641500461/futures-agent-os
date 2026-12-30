"""Invocation-local catalog policy for already tool-free model contracts.

Only server names are retained from local configuration. Login files and global
configuration are never changed; effective readback is projected before receipt.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tomllib
from collections.abc import Mapping
from typing import Any

from openai_codex import CodexError
from openai_codex.generated.v2_all import ConfigReadResponse

VERSION = "codex-empty-tool-environment/1"
_DISABLED_FEATURES = (
    "shell_tool",
    "apps",
    "multi_agent",
    "plugins",
    "skill_search",
    "browser_use",
    "in_app_browser",
    "computer_use",
    "image_generation",
    "code_mode_host",
    "sleep_tool",
    "tool_suggest",
    "goals",
    "hooks",
    "view_image",
)


def _configured_mcp_names() -> list[str]:
    config_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    config_file = config_home / "config.toml"
    names: list[str] = []
    if config_file.exists():
        with config_file.open("rb") as source:
            configured = tomllib.load(source).get("mcp_servers", {})
        if not isinstance(configured, dict):
            raise CodexError("Provider environment MCP configuration shape is invalid")
        names = sorted(configured)
    # Pinned CLI dotted overrides accept bare keys; never interpolate other keys.
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", name) for name in names):
        raise CodexError("Provider environment MCP server key is unsupported")
    return names


def empty_tool_environment_policy() -> dict[str, Any]:
    return {
        "version": VERSION,
        "config_overrides": {
            **{f"features.{name}": False for name in _DISABLED_FEATURES},
            "skills.include_instructions": False,
            "skills.bundled.enabled": False,
            "skills.max_context_tokens": 1,
            "web_search": "disabled",
            **{f"mcp_servers.{name}.enabled": False for name in _configured_mcp_names()},
        },
        "mcp_policy": "DISABLE_ALL_CONFIGURED_SERVERS_AND_VERIFY",
        "effective_config_check": "BEFORE_THREAD_START",
        # The pinned runner forces this backend on. shell_tool controls exposure.
        "unified_exec": "NOT_DISABLED_BACKEND_ONLY",
    }


def empty_tool_environment_binding() -> dict[str, Any]:
    policy = empty_tool_environment_policy()
    encoded = json.dumps(policy, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"policy": policy, "sha256": hashlib.sha256(encoded.encode()).hexdigest()}


def empty_tool_config_overrides() -> tuple[str, ...]:
    """Project configured server names into explicit per-process disable flags."""
    settings = empty_tool_environment_policy()["config_overrides"]
    return tuple(f"{key}={json.dumps(value)}" for key, value in settings.items())


def verify_empty_tool_environment(client: Any, cwd: str, overrides: tuple[str, ...]) -> dict[str, Any]:
    """Fail before sampling on ignored flags or an inherited enabled MCP server."""
    readback = client.request("config/read", {"cwd": cwd, "includeLayers": False}, response_model=ConfigReadResponse)
    config = readback.config.model_dump(mode="json", by_alias=True)
    selected: dict[str, Any] = {}
    for key, expected in empty_tool_environment_policy()["config_overrides"].items():
        value: Any = config
        for part in key.split("."):
            value = value.get(part) if isinstance(value, Mapping) else None
        if type(value) is not type(expected) or value != expected:
            raise CodexError("Provider environment effective setting mismatch")
        selected[key] = value
    servers = config.get("mcp_servers", {})
    if (
        not isinstance(servers, Mapping)
        or set(servers) != set(_configured_mcp_names())
        or any(not isinstance(value, Mapping) or value.get("enabled") is not False for value in servers.values())
    ):
        raise CodexError("Provider environment contains an enabled MCP server")
    return {
        **empty_tool_environment_binding(),
        "applied_config_overrides": list(overrides),
        "effective_settings": selected,
        "effective_mcp_servers": {name: {"enabled": False} for name in sorted(servers)},
        "verification": "MATCHED_BEFORE_THREAD_START",
    }
