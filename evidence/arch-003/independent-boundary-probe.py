import json
import runpy
import tempfile
from pathlib import Path
from datetime import UTC, datetime
from unittest.mock import patch
import futures_agent_os.agent_orchestration.arch_experts as expert

h = runpy.run_path("tests/contract/test_arch_003_experts.py")
results = []
for mutation in (
    "token_over_budget",
    "optional_token_overflow",
    "unknown_input_reference",
    "provider_model_mismatch",
    "provider_tool_call",
):
    with tempfile.TemporaryDirectory() as tmp:
        now = datetime.now(UTC)
        base = h["Transport"]()
        owner = h["coordinator"](Path(tmp), now, base)

        def transport(req):
            response = base(req)
            if mutation == "token_over_budget":
                response["usage"] = {"inputTokens": 20000, "outputTokens": 1, "totalTokens": 20001}
            if mutation == "optional_token_overflow":
                response["usage"]["reasoningOutputTokens"] = 2
            if mutation == "provider_model_mismatch":
                response["model"] = "different"
            if mutation == "provider_tool_call":
                response["server_requests"] = ["shell"]
            if mutation == "unknown_input_reference":
                out = json.loads(response["final_texts"][0])
                out["evidence_refs"] = ["not-supplied"]
                response["final_texts"] = [json.dumps(out)]
            return response

        owner.transport = transport
        out = owner.run(h["snapshot"](now), now, h["MemoryJournal"](), "independent-" + mutation)
        assert out["decision"] == "DEFER" and out["candidate_ready"] is False, (
            mutation,
            out.get("decision"),
            out.get("candidate_ready"),
            out.get("failure_code"),
        )
        results.append({"probe": mutation, "verdict": "PASS", "calls": base.calls})
with tempfile.TemporaryDirectory() as tmp:
    now = datetime.now(UTC)
    base = h["Transport"](roles=[], candidate=False)
    owner = h["coordinator"](Path(tmp), now, base)
    seen = []

    def transport(req):
        seen.append(req["timeout_seconds"])
        return base(req)

    owner.transport = transport
    ticks = iter([0, 109, 114])
    with patch.object(expert, "monotonic", side_effect=lambda: next(ticks, 119)):
        out = owner.run(h["snapshot"](now), now, h["MemoryJournal"](), "deadline-shrink")
    assert seen == [1], seen
    results.append(
        {"probe": "remaining_graph_deadline_passed_to_transport", "verdict": "PASS", "request_timeout_seconds": seen}
    )
print(json.dumps({"actual_provider_calls": False, "results": results}, indent=2))
