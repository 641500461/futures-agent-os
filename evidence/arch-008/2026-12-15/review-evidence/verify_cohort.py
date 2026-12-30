"""Revalidate the stored, isolated model responses without any new model calls."""

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
import json
import re

from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_experts import (
    ExpertRegistry,
    digest,
    invoke,
    strategy_intent_contract_input,
)
from futures_agent_os.agent_orchestration.research_model_view import simulation_model_summary, uses_direct_strategy

HERE = Path(__file__).resolve().parent
PRIVATE = Path(".runtime/arch008-20261215-review-evidence/replay-private")


def read(path):
    return json.loads(path.read_text())


def main():
    cfg = read(Path(".runtime/maint004/installed.json"))
    profile, binding = ExpertRegistry(Path(cfg["expert_registry"])).resolve("strategy", cfg, datetime.now(UTC))
    policy = read(Path(cfg["execution_policy"]))
    assert profile.model == "gpt-6.2-sol" and profile.effort == "low" and profile.revision == 7
    assert cfg["decision_scope"] == "main-lh-i-simulation" and not cfg["real_routing_enabled"]
    index = read(HERE / "checks/cohort-results.json")
    assert len(index) == len({row["id"] for row in index}) == 32
    assert sum(row["prior_exact_capture"] for row in index) == 13
    counts = Counter()
    tags = Counter()
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
    )
    with db.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        assert c.scalar(text("show transaction_read_only")) == "on"
        for row in index:
            uid = row["id"]
            prev, snap = c.execute(
                text("""SELECT t.content,s.content FROM agent_shadow.expert_trace t
            JOIN agent_shadow.artifact s USING(run_id) WHERE t.run_id=:id AND t.task_key='strategy'
            AND s.kind='SNAPSHOT'"""),
                {"id": uid},
            ).one()
            assert snap["account_id"] == cfg["account_id"] and uses_direct_strategy(snap, policy)
            assert (
                prev["status"] == "DEFERRED" and digest(prev["input"]) == row["original_input"] == prev["input_sha256"]
            )
            assert prev["profile"] == binding["profile"]
            assert prev["input"]["parent_run_id"] == uid
            prior = prev["input"]["snapshot"]
            view = simulation_model_summary(snap, full_snapshot_ref=prior["full_snapshot_ref"])
            assert set(view) == set(prior) | {"window_evidence", "review_facts"} and all(
                view[k] == v for k, v in prior.items()
            )
            updated = strategy_intent_contract_input({**prev["input"], "snapshot": view}, snap, policy)
            assert digest(updated) == row["new_input"]
            cache = read(PRIVATE / f"{uid}.strategy.{row['new_input'][:16]}.json")
            assert cache["input"] == updated and cache["profile_sha256"] == row["profile"] == digest(binding["profile"])
            receipt = cache["provider_receipt"]
            result = invoke(profile, updated, lambda _: receipt, profile_payload=binding["profile"])
            assert result.get("status") == row["status"] == "COMPLETED" and not result["tool_calls"]
            assert result["output"] == cache["output"] and result["output"]["decision"] == row["decision"]
            counts[row["decision"]] += 1
            for label, pattern in {
                "protective_terms": "stop|protec|loss",
                "cost_terms": "cost|fee|round.trip",
                "rounded": "rounded",
            }.items():
                tags[label] += bool(re.search(pattern, result["output"]["summary"], re.I))
    db.dispose()
    return dict(
        frozen_inputs=len(index), decisions=counts, summary_mentions_not_causes=tags, remote_calls=0, order_calls=0
    )


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
