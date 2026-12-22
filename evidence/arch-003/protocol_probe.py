"""One exact failed role probe with metadata-only SDK protocol instrumentation.

Run from repository root: uv run python evidence/arch-003/protocol_probe.py
Never writes global config, business DB, raw transport text or credentials.
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from openai_codex.client import CodexClient
from openai_codex._message_router import MessageRouter
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport

role = sys.argv[1] if len(sys.argv) > 1 else "main_synthesize"
path = Path(f"evidence/arch-003/protocol-diagnostic-{role}-2026-10-25.json")
events = []
start = monotonic()


def log(value):
    events.append({"elapsed_seconds": round(monotonic() - start, 6), **value})
    path.write_text(
        json.dumps({"purpose": f"single failed {role} protocol diagnostic", "events": events}, indent=2) + "\n"
    )


for name in ("start", "initialize", "thread_start", "turn_start", "close"):
    original = getattr(CodexClient, name)

    def wrapped(self, *args, _name=name, _original=original, **kwargs):
        log({"operation": _name, "phase": "begin"})
        try:
            value = _original(self, *args, **kwargs)
            entry = {"operation": _name, "phase": "end"}
            if _name == "thread_start":
                meta = value.model_dump(mode="json", by_alias=True)
                entry.update(
                    model=meta.get("model"),
                    model_provider=meta.get("modelProvider"),
                    reasoning_effort=meta.get("reasoningEffort"),
                )
            if _name == "turn_start":
                turn = value.turn.model_dump(mode="json", by_alias=True)
                entry.update(status=turn.get("status"), reasoning_effort=turn.get("reasoningEffort"))
            log(entry)
            return value
        except BaseException as error:
            log({"operation": _name, "phase": "error", "error_type": type(error).__name__})
            raise

    setattr(CodexClient, name, wrapped)

route = MessageRouter.route_notification


def traced(self, notification):
    payload = notification.payload
    value = payload.model_dump(mode="json", by_alias=True) if hasattr(payload, "model_dump") else {}
    turn_id = self._notification_turn_id(notification)
    entry = {
        "notification": notification.method,
        "payload_keys": list(value),
        "has_turn_id": turn_id is not None,
        "turn_queue_registered": turn_id in self._turn_notifications,
        "payload_type": type(payload).__name__,
    }
    if notification.method == "item/completed":
        item = value.get("item", {})
        entry.update(item_type=item.get("type"), text_length=len(item.get("text", "")))
    if notification.method == "turn/completed":
        turn = value.get("turn", {})
        entry.update(
            status=turn.get("status"),
            reasoning_effort=turn.get("reasoningEffort"),
            has_error=turn.get("error") is not None,
        )
    if notification.method == "thread/tokenUsage/updated":
        entry["usage"] = value.get("tokenUsage")
    if notification.method == "error":
        error = value.get("error", {})
        entry.update(error_keys=list(error), error_code=error.get("codexErrorInfo"), will_retry=value.get("willRetry"))
        message = error.get("message", "")
        # Only store diagnostic schema/provider errors, never arbitrary raw server text.
        if any(
            fragment in message.lower()
            for fragment in ("invalid schema", "rate limit", "usage limit", "quota", "overloaded", "not supported")
        ):
            entry["diagnostic_message"] = message[:1000]
    log(entry)
    return route(self, notification)


MessageRouter.route_notification = traced
context = json.loads(Path("evidence/arch-003/frozen-research-context-2026-10-25.json").read_text())
profile = ExpertProfile(
    role,
    f"arch003-{role}-diagnostic",
    1,
    "gpt-6.1-sol",
    "low",
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    timeout_seconds=60,
)
log(
    {
        "probe_started_at": datetime.now(UTC).isoformat(),
        "profile": profile.payload(),
        "input_bytes": len(json.dumps(context).encode()),
    }
)
receipt = invoke(profile, context, OfficialCodexAppServerTransport(codex_bin=profile.runner_binary))
log(
    {
        "result_status": receipt["status"],
        "failure_code": receipt.get("failure_code"),
        "deadline_exceeded": receipt.get("deadline_exceeded"),
        "provider_receipt": receipt.get("provider_receipt"),
    }
)
