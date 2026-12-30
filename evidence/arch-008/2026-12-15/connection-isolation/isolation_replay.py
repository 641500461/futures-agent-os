"""Replay the first unavailable dependency of all 107 affected workflows.

Database and local registry are read-only. A model never receives these historical
inputs. No provider, order, or journal write is allowed. The second arm exercises
the old receipt or timer through a strictly local substitute transport.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
import hashlib
import json
from sqlalchemy import create_engine, text

from connection_window import START, END
from futures_agent_os.agent_orchestration import arch_experts as graph
from futures_agent_os.adapters import codex_app_server as adapter


def sha(module):
    return hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()


class Reference:
    def __init__(self, cfg):
        self.real = graph.ExpertRegistry(Path(cfg["expert_registry"]))
        now = datetime.now(UTC)
        self.bindings = {role: self.real.resolve(role, cfg, now) for role in ["main_select", "strategy"]}

    def declared_specialist_cap(self, role):
        return self.real.declared_specialist_cap(role)

    def resolve(self, role, _snap, _now):
        return self.bindings[role]


class Replay:
    def __init__(self, row, reuse):
        self.expected = row.task_key
        self.frozen = row.trace
        self.reuse = reuse
        self.provider = []
        self.journal = []
        self.created = []

    def get(self, key, request_hash):
        self.journal.append(key)
        assert key == self.expected
        assert request_hash == graph.digest({"input": self.frozen["input"], "profile": self.frozen["profile"]})
        return self.frozen if self.reuse else None

    def put(self, key, request_hash, trace):
        self.created.append(key)
        assert key == self.expected and not self.reuse
        assert request_hash == graph.digest({"input": trace["input"], "profile": trace["profile"]})
        return trace

    def __call__(self, payload):
        self.provider.append(self.expected)
        assert not self.reuse and len(self.provider) == 1
        assert payload["input"] == graph.canonical(self.frozen["input"]) and not payload["tools"]
        if self.frozen.get("provider_receipt"):
            assert self.frozen["provider_receipt"]["status"] == "failed"
            return self.frozen["provider_receipt"]
        detail = self.frozen["timeout_provenance"]
        assert detail["origin"] == "LOCAL_TRANSPORT_TIMER" and detail["wait_stage"] == "turn_notification"
        raise adapter.LocalProviderDeadlineExceeded(detail["wait_stage"], detail["original_error_type"])


def load(cfg):
    engine = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=55000"},
    )
    with engine.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        assert c.scalar(text("SHOW transaction_read_only")) == "on"
        records = (
            c.execute(
                text("""SELECT r.run_id,t.task_key,t.content AS trace,s.content AS snap,
            a.content->>'snapshot_sha256' AS snap_digest, a.content->>'started_at' AS started,
            a.content#>>'{traces,main_synthesize,status}' AS synthesis
            FROM agent_checkpoint.v3_autonomy_workflow_run r
            JOIN agent_shadow.expert_trace t ON t.run_id=r.run_id AND t.task_key IN ('main_select','strategy') AND t.recorded_at<:hi
            JOIN agent_shadow.artifact s ON s.run_id=t.run_id AND s.kind='SNAPSHOT' AND s.recorded_at<:hi
            JOIN agent_shadow.artifact a ON a.run_id=t.run_id AND a.kind='OPPORTUNITY_SCAN' AND a.recorded_at<:hi
            WHERE r.created_at>=:lo AND r.created_at<:hi AND r.trigger_payload->>'decision_scope'=:scope
              AND r.trigger_payload->>'account_id'=:acc AND r.trigger_payload->>'instrument'=ANY(:instruments)
            ORDER BY r.created_at,r.run_id"""),
                dict(
                    lo=datetime.fromisoformat(START),
                    hi=datetime.fromisoformat(END),
                    scope=cfg["decision_scope"],
                    acc=cfg["account_id"],
                    instruments=cfg["instruments"],
                ),
            )
            .mappings()
            .all()
        )
    engine.dispose()
    assert len(records) == len({r.run_id for r in records}) == 107
    return records


def evaluate(cfg, registry, rows, reuse):
    counts = Counter()
    reasons = Counter()
    summary = []
    policy = json.loads(Path(cfg["execution_policy"]).read_text())
    for row in rows:
        key = row.task_key
        assert row.trace["status"] == "DEFERRED" and "output" not in row.trace
        assert row.trace["input_sha256"] == graph.digest(row.trace["input"])
        assert row.trace["profile"] == registry.bindings[key][1]["profile"]
        assert row.trace["binding"] == registry.bindings[key][1]
        assert row.trace["input"]["parent_run_id"] == str(row.run_id)
        assert row.snap["account_id"] == cfg["account_id"] and graph.digest(row.snap) == row.snap_digest
        before = graph.digest(row.trace)
        local = Replay(row, reuse)
        service = graph.ExpertShadowCoordinator(registry, local, None, policy)
        result = service.run(row.snap, datetime.fromisoformat(row.started), local, str(row.run_id))
        assert local.journal == [key] and local.provider == local.created == ([] if reuse else [key])
        assert graph.digest(row.trace) == before and graph.digest(row.snap) == row.snap_digest
        assert result.get("evaluation_status") == "NOT_EVALUATED" and result.get("availability_roles") == [key], (
            key,
            result.get("failure_code"),
            result.get("evaluation_status"),
        )
        assert result["decision"] == "DEFER" and result["candidate_ready"] is False
        assert not result["execution_authority"] and not result["side_effects"]
        assert set(result["traces"]) == {key}
        trace = result["traces"][key]
        assert trace["status"] == "DEFERRED" and trace["checkpoint_reused"] is reuse and "output" not in trace
        assert trace["failure_code"] == row.trace["failure_code"]
        issue = trace["availability_issue"]
        assert issue == ("LOCAL_TIMEOUT" if row.trace.get("timeout_provenance") else "PROVIDER_UNAVAILABLE")
        counts[(key, issue)] += 1
        reasons[result.get("failure_code")] += 1
        if key == "strategy":
            assert result["synthesis_dispatch"]["status"] == "NOT_INVOKED"
        summary.append([str(row.run_id), before, key, issue, result.get("failure_code")])
    return dict(
        workflows=len(rows),
        not_evaluated=len(summary),
        diagnostic_counts={f"{k}/{v}": n for (k, v), n in counts.items()},
        result_codes=dict(reasons),
        synthesis_calls=0,
        extra_synthesis_avoided_vs_original=sum(row.synthesis is not None for row in rows),
        decisions_digest=graph.digest(summary),
        unchanged_inputs_and_receipts=len(rows),
        orders_authorized=0,
    )


def main():
    cfg = json.loads(Path(".runtime/maint004/installed.json").read_text())
    assert (
        cfg["decision_scope"] == "main-lh-i-simulation"
        and cfg["real_routing_enabled"] is False
        and len(cfg["instruments"]) == 10
    )
    rows = load(cfg)
    registry = Reference(cfg)
    old = evaluate(cfg, registry, rows, True)
    fresh = evaluate(cfg, registry, rows, False)
    assert old == fresh
    print(
        json.dumps(
            dict(
                installed_sha256={"graph": sha(graph), "sdk": sha(adapter)},
                receipt_view=old,
                local_failure_injection=fresh,
                remote_calls=0,
                owner_calls=0,
                note="Same 107 workflows in each arm. No inferred disconnection labels on historic timeouts or generic failed replies.",
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
