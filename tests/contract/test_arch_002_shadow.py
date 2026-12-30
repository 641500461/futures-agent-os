"""ARCH-002 calendar and exact Main boundary contracts."""

from __future__ import annotations

import sys
import hashlib
import json
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from futures_agent_os.agent_orchestration.arch_shadow import MainProfile, call_main, due_calendar_events
from futures_agent_os.adapters import codex_app_server


def _calendar(path: Path, *, closure: bool = False) -> str:
    payload = {
        "schema_version": "tqsdk-trading-calendar-release-v1",
        "release_version": 3,
        "schedules": [
            {
                "variety": "SHFE.AG",
                "trading_date": "2026-10-13",
                "revision_ref": "night-v1",
                "supersedes": [],
                "provenance": {"source_ref": "exchange-reviewed-release", "acquired_at": "2026-10-12T00:00:00Z"},
                "sessions": [
                    {
                        "name": "NIGHT",
                        "phases": [
                            {
                                "phase": "CONTINUOUS",
                                "starts_at": "2026-10-12T21:00:00+08:00",
                                "ends_at": "2026-10-13T02:30:00+08:00",
                            },
                            {
                                "phase": "BREAK",
                                "starts_at": "2026-10-13T02:30:00+08:00",
                                "ends_at": "2026-10-13T03:00:00+08:00",
                            },
                        ],
                    }
                ],
            },
        ],
        "closures": (
            [
                {
                    "exchange": "SHFE",
                    "calendar_date": "2026-10-13",
                    "revision_ref": "close-v1",
                    "supersedes": [],
                    "provenance": {"acquired_at": "2026-10-12T00:00:00Z"},
                }
            ]
            if closure
            else []
        ),
    }
    raw = json.dumps(payload).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _due(path: Path, sha: str, now: str):
    return due_calendar_events(
        path,
        sha,
        account_id="sim-account",
        decision_scope="ag-research",
        instrument="SHFE.AG2612",
        now=datetime.fromisoformat(now),
    )


def test_explicit_night_occurrences_cross_midnight_and_deduplicate(tmp_path: Path) -> None:
    path = tmp_path / "calendar.json"
    sha = _calendar(path)
    events = _due(path, sha, "2026-10-13T00:13:00+08:00")
    assert events
    assert events[-1].trading_date == "2026-10-13"
    assert events[-1].scheduled_for.date().isoformat() == "2026-10-13"
    assert len({event.key for event in events}) == len(events)
    assert _due(path, sha, "2026-10-13T02:45:00+08:00")[-1].scheduled_for < datetime.fromisoformat(
        "2026-10-13T02:30:00+08:00"
    )


def test_closure_break_future_and_modified_release_never_emit(tmp_path: Path) -> None:
    path = tmp_path / "calendar.json"
    sha = _calendar(path, closure=True)
    assert _due(path, sha, "2026-10-13T00:13:00+08:00") == ()
    sha = _calendar(path)
    assert _due(path, sha, "2026-10-12T20:55:00+08:00") == ()
    path.write_text(path.read_text() + " ")
    with pytest.raises(ValueError, match="pinned"):
        _due(path, sha, "2026-10-13T00:13:00+08:00")


def _profile() -> MainProfile:
    return MainProfile(
        "main-shadow",
        1,
        "codex_app_server",
        "gpt-6.1-sol",
        "low",
        60,
        20_000,
        sys.executable,  # The fake transport only needs a local executable supporting --version.
    )


def _context() -> dict[str, object]:
    return {
        "quote_records": [{"snapshot_id": "market_snapshot_abc", "bid_price": "100", "ask_price": "101"}],
        "execution_authority": False,
    }


def _response(**changes: object) -> dict[str, object]:
    result: dict[str, object] = {
        "status": "completed",
        "timed_out": False,
        "model": "gpt-6.1-sol",
        "reasoning_effort": "low",
        "model_provider": "openai",
        "provider_response_observed": True,
        "reroutes": [],
        "dynamic_calls": [],
        "server_requests": [],
        "item_types": ["agentMessage"],
        "final_texts": [
            json.dumps(
                {
                    "decision": "NO_TRADE",
                    "summary": "No confirmed opportunity",
                    "evidence_refs": ["market_snapshot_abc"],
                }
            )
        ],
        "usage": {
            "inputTokens": 80,
            "outputTokens": 20,
            "totalTokens": 100,
            "cachedInputTokens": 0,
            "cacheWriteInputTokens": 0,
            "reasoningOutputTokens": 0,
        },
    }
    result.update(changes)
    return result


def test_exact_main_receipt_and_unknown_refs_fail_closed() -> None:
    calls = []

    def valid(request):
        calls.append(request)
        return _response()

    assert call_main(_profile(), _context(), valid)["decision"] == "NO_TRADE"
    assert calls[0]["tools"] == ()
    assert calls[0]["runner_binary"] == _profile().runner_binary
    for mutation in (
        {"reasoning_effort": "medium"},
        {"model": "gpt-5.6-terra"},
        {"model_provider": "unexpected"},
        {"reroutes": [{"from": "gpt-6.1-sol"}]},
        {"server_requests": ["item/tool/call"]},
        {"status": "failed"},
        {"item_types": ["commandExecution"]},
        {"item_types": []},
        {"item_types": "agentMessage"},
        {"usage": {"inputTokens": 80, "outputTokens": 20, "totalTokens": True}},
        {"usage": {"inputTokens": 80, "outputTokens": 20, "totalTokens": -1}},
        {"usage": {"inputTokens": 80, "outputTokens": 20, "totalTokens": 99}},
        {"usage": {"inputTokens": 80, "totalTokens": 100}},
        {"usage": {"inputTokens": 80, "outputTokens": 20, "totalTokens": 100, "cachedInputTokens": 81}},
        {
            "final_texts": [
                json.dumps({"decision": "NO_TRADE", "summary": "No opportunity", "evidence_refs": ["unknown"]})
            ]
        },
    ):
        assert call_main(_profile(), _context(), lambda _request: _response(**mutation))["decision"] == "DEFER"


def test_no_numeric_or_trade_output_and_provider_exception_defer() -> None:
    trade = json.dumps({"decision": "TRADE", "summary": "Enter", "evidence_refs": ["market_snapshot_abc"]})
    numeric = json.dumps({"decision": "NO_TRADE", "summary": "Price is 100", "evidence_refs": ["market_snapshot_abc"]})
    for output in (trade, numeric):
        assert (
            call_main(_profile(), _context(), lambda _request: _response(final_texts=[output]))["decision"] == "DEFER"
        )

    def unavailable(_request):
        raise OSError("provider unavailable")

    assert call_main(_profile(), _context(), unavailable)["failure_code"] == "OSError"


@pytest.mark.parametrize("blocked_stage", ["startup", "initialize", "notification"])
def test_official_transport_deadline_covers_sdk_waits_and_main_defers(
    monkeypatch: pytest.MonkeyPatch,
    blocked_stage: str,
) -> None:
    released = threading.Event()
    closed = threading.Event()
    actual_timer = threading.Timer

    class FastTimer(actual_timer):
        def __init__(self, _seconds: int, callback: Any) -> None:
            super().__init__(0.02, callback)

    class Dump:
        def __init__(self, payload: dict[str, object], identifier: str = "turn") -> None:
            self.payload = payload
            self.id = identifier

        def model_dump(self, **_kwargs: object) -> dict[str, object]:
            return self.payload

    class WaitingClient:
        def __init__(self, _config: object, *, approval_handler: object) -> None:
            self.approval_handler = approval_handler

        def start(self) -> None:
            if blocked_stage == "startup":
                released.wait(2)
                raise OSError("closed while starting")

        def initialize(self) -> None:
            if blocked_stage == "initialize":
                released.wait(2)
                raise OSError("closed while initializing")

        def request(self, method, params, *, response_model):
            from futures_agent_os.adapters.provider_environment import empty_tool_environment_policy

            if blocked_stage == "config_read":
                released.wait(2)
                raise OSError("closed while reading effective configuration")
            config = {}
            for key, value in empty_tool_environment_policy()["config_overrides"].items():
                target = config
                parts = key.split(".")
                for part in parts[:-1]:
                    target = target.setdefault(part, {})
                target[parts[-1]] = value
            return SimpleNamespace(config=Dump(config))

        def thread_start(self, _params: object) -> object:
            return SimpleNamespace(
                thread=SimpleNamespace(id="thread"),
                model="gpt-6.1-sol",
                model_provider="openai",
                model_dump=lambda **_kwargs: {"reasoningEffort": "low"},
            )

        def turn_start(self, _thread_id: str, _input: str, _params: object) -> object:
            return SimpleNamespace(turn=Dump({"effort": "low"}))

        def next_turn_notification(self, _turn_id: str) -> object:
            released.wait(2)
            raise OSError("closed while waiting for turn")

        def close(self) -> None:
            closed.set()
            released.set()

    monkeypatch.setattr(codex_app_server, "CodexClient", WaitingClient)
    monkeypatch.setattr(codex_app_server, "Timer", FastTimer)
    profile = MainProfile("deadline-test", 1, "codex_app_server", "gpt-6.1-sol", "low", 1, 1000, "/bin/echo")
    started = time.monotonic()
    decision = call_main(profile, _context(), codex_app_server.OfficialCodexAppServerTransport())
    assert time.monotonic() - started < 0.5
    assert closed.is_set()
    assert decision["decision"] == "DEFER"
    assert decision["failure_code"] == "LocalProviderDeadlineExceeded"
