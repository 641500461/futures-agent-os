"""Compare two synthetic coordinators under identical post-interruption inputs.

Uses a disposable, in-memory journal per request and deterministic test replies.
No DB access, provider, network, execution owner or real market data.
"""

from __future__ import annotations
import json
from pathlib import Path
import sys
import tempfile
from datetime import UTC, datetime
import hashlib
from copy import deepcopy

from futures_agent_os.adapters import codex_app_server as adapter
from futures_agent_os.agent_orchestration import arch_experts as experts


def main():
    root = Path(experts.__file__).resolve().parents[3]
    assert (root / "tests/contract/test_arch_008_strategy_data_graph.py").is_file()
    sys.path.insert(0, str(root / "tests/contract"))
    from test_arch_003_experts import MemoryJournal, Transport
    from test_arch_008_strategy_data_graph import graph

    class Offline(Transport):
        failure = None
        count = 0

        def __call__(self, req):
            role = req["instructions"].split("role=", 1)[1].split(".", 1)[0]
            if self.failure is not None and role == self.failure[0]:
                self.count += 1
                if self.failure[1] == "timer":
                    raise adapter.LocalProviderDeadlineExceeded("turn_notification", "TimeoutError")
                receipt = super().__call__(req)
                receipt.update(status="failed", provider_failure={"code": "other"}, final_texts=[])
                return receipt
            return super().__call__(req)

    with tempfile.TemporaryDirectory(prefix="fao-memory-") as tmp:
        outage = Offline(roles=["strategy"])
        reference = Transport(roles=["strategy"])
        graph1, data, now, _ = graph(Path(tmp), outage)
        isolated_copy = Path(tmp) / "independent-registry.json"
        isolated_copy.write_bytes(graph1.registry.path.read_bytes())
        graph2 = experts.ExpertShadowCoordinator(
            experts.ExpertRegistry(isolated_copy), reference, None, deepcopy(graph1.execution_policy)
        )
        policy_hash = experts.digest(graph1.execution_policy)
        snapshot_hash = experts.digest(data)
        chain = (
            [("strategy", "timer")] * 91
            + [("strategy", "failed")] * 4
            + [("main_select", "timer")] * 10
            + [("main_select", "failed")] * 2
        )
        old_journal = None
        old_bytes = None
        for i, issue in enumerate(chain):
            outage.failure = issue
            journal = MemoryJournal()
            before = outage.count
            result = graph1.run(data, now, journal, f"synthetic-interrupted-{i}")
            assert result.get("evaluation_status") == "NOT_EVALUATED", (i, result.get("failure_code"))
            assert result.get("decision") == "DEFER" and not result["candidate_ready"]
            assert "main_synthesize" not in result["traces"] and before + 1 == outage.count
            assert not result.get("side_effects") and not result["execution_authority"]
            if not i:
                old_journal = journal
                old_bytes = experts.canonical(journal.entries)
        assert experts.digest(data) == snapshot_hash and policy_hash == experts.digest(graph1.execution_policy)
        assert graph1.registry.path.read_bytes() == isolated_copy.read_bytes()
        outage.failure = None
        before_reuse = len(outage.calls)
        old = graph1.run(data, now, old_journal, "synthetic-interrupted-0")
        assert before_reuse == len(outage.calls)
        assert old.get("evaluation_status") == "NOT_EVALUATED" and not old["candidate_ready"]
        assert old_bytes == experts.canonical(old_journal.entries) and outage.count == len(chain)
        assert all(t["checkpoint_reused"] for t in old["traces"].values())

        fresh = deepcopy(data)
        t = datetime.now(UTC)
        fresh["snapshot_at"] = t.isoformat()
        quotes = fresh["research_fields"]["quotes"]
        quotes["available_at"] = t.isoformat()
        # Preserve synthetic sample times relative to their own minute buckets.
        shift = t.replace(second=0, microsecond=0) - now.replace(second=0, microsecond=0)
        quotes["sample_times"] = [(datetime.fromisoformat(s) + shift).isoformat() for s in quotes["sample_times"]]
        assert experts.digest(fresh) != snapshot_hash
        outputs = []
        for name, change in (
            ("positive", {}),
            ("critic_reject", {"pre_trade_critic": {"critic_verdict": "REJECT"}}),
            ("risk_high", {"risk_analyst": {"severity": "HIGH"}}),
            ("no_trade", {}),
        ):
            candidate = name == "positive"
            for fake in (outage, reference):
                fake.candidate = name != "no_trade"
                fake.roles = ["strategy"] if fake.candidate else []
                fake.change = deepcopy(change)
            case = "synthetic-new-" + name
            after = graph1.run(deepcopy(fresh), t, MemoryJournal(), case)
            clean = graph2.run(deepcopy(fresh), t, MemoryJournal(), case)
            assert after["candidate_ready"] is clean["candidate_ready"] is candidate
            assert after["decision"] == clean["decision"]
            assert not after.get("side_effects") and not after["execution_authority"]
            assert set(after["traces"]) == set(clean["traces"])
            for role, trace in after["traces"].items():
                control = clean["traces"][role]
                assert trace["status"] == control["status"] == "COMPLETED"
                assert trace["input_sha256"] == control["input_sha256"], role
                assert experts.canonical(trace["output"]) == experts.canonical(control["output"]), role
                assert not trace["checkpoint_reused"] and not trace.get("availability_issue")
            outputs.append(
                {
                    "test_reply": name,
                    "matching_role_inputs_and_outputs": sorted(after["traces"]),
                    "both_candidate_ready": candidate,
                    "both_flow_decision": after["decision"],
                    "owner_calls": 0,
                }
            )
        return {
            "scope": "SYNTHETIC_PAIRED_GRAPH_ONLY",
            "outage_requests": len(chain),
            "local_timeouts": 101,
            "failed_replies": 6,
            "strategy_local_timeouts": 91,
            "historical_retries_reopened": 0,
            "old_journal_unchanged": True,
            "provider_calls": 0,
            "orders": 0,
            "source_graph_sha256": hashlib.sha256(Path(experts.__file__).read_bytes()).hexdigest(),
            "fresh_request_pair_checks": outputs,
        }


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
