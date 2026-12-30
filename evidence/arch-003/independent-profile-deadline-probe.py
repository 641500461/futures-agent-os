"""Fixture-only deadline and checkpoint probe; no actual provider calls."""

import json
import runpy
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke, digest

helpers = runpy.run_path("tests/contract/test_arch_003_experts.py")
with tempfile.TemporaryDirectory() as tmp:
    now = datetime.now(UTC)
    transport = helpers["Transport"]()
    owner = helpers["coordinator"](Path(tmp), now, transport)
    registry = json.loads(owner.registry.path.read_text())
    for role, entry in registry["profiles"].items():
        config = {**entry["config"], "timeout_seconds": 60}
        receipt = invoke(ExpertProfile(**config), entry["qualification"]["input"], helpers["Transport"]())
        entry.update(config=config, qualification=receipt)
    registry["activation"]["profiles_sha256"] = digest(
        {k: v["qualification"]["profile_sha256"] for k, v in registry["profiles"].items()}
    )
    owner.registry.path.write_text(json.dumps(registry))
    requests = []

    def capture(request):
        requests.append(request["timeout_seconds"])
        return transport(request)

    owner.transport = capture
    journal = helpers["MemoryJournal"]()
    first = owner.run(helpers["snapshot"](now), now, journal, "independent-long-profile")
    second = owner.run(helpers["snapshot"](now), now, journal, "independent-long-profile")
    assert first["candidate_ready"] and second["candidate_ready"]
    assert len(requests) == 8 and all(20 < timeout <= 60 for timeout in requests)
    assert second["usage"]["new_provider_turns"] == 0 and second["usage"]["reused_provider_turns"] == 8
    limits = {
        item["task"]["task_key"]: item["task"]["limits"]["max_wall_millis"] for item in first["fan_in"]["executions"]
    }
    assert set(limits.values()) == {65000}
    assert first["graph_budget"]["max_wall_seconds"] == 120
    result = {
        "kind": "FIXTURE_ONLY_POST_CAP_FIX",
        "verdict": "PASS",
        "actual_provider_calls": False,
        "qualification_profile_seconds": 60,
        "runtime_request_seconds": requests,
        "specialist_task_limit_millis": limits,
        "graph_limit_seconds": 120,
        "workflow_lease_seconds": 180,
        "replay_new_provider_turns": second["usage"]["new_provider_turns"],
        "replay_reused_provider_turns": second["usage"]["reused_provider_turns"],
    }
    Path("evidence/arch-003/independent-profile-deadline-results.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
