"""Default read-only preflight; --apply writes candidate files or calls qualification.

Run with candidate src first in PYTHONPATH. Never modifies installed configuration,
business DB, launchd, or source. The reviewed implementation supplies --policy.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path

from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration import arch_experts as expert
from futures_agent_os.agent_orchestration import arch_full_phase as full
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.contracts import ArtifactKind
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry
from futures_agent_os.shared_kernel import RecordedAt

ROOT = Path(__file__).resolve().parents[5]
HERE = Path(__file__).resolve().parent
CANDIDATE = ROOT / ".runtime/arch008-strategy-data-candidate"
ROLES = ("main_select", "main_synthesize", "market_regime", "research", "strategy")
URL = "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"


def read(path):
    return json.loads(path.read_text())


def write_new(path, value):
    with path.open("x") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")


def frozen_input():
    engine = create_engine(URL)
    try:
        with engine.connect() as c:
            c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            c.execute(text("SET LOCAL statement_timeout='10s'"))
            snapshot_metadata = dict(
                c.execute(
                    text(
                        "SELECT transaction_timestamp() cutoff, "
                        "current_setting('transaction_read_only') read_only, "
                        "current_setting('transaction_isolation') isolation"
                    )
                )
                .mappings()
                .one()
            )
            config = read(ROOT / ".runtime/maint004/installed.json")
            params = {
                "account": config["account_id"].removeprefix("simulation_account_"),
                "typed": config["account_id"],
                "config": config["config_version"],
            }
            producer = dict(
                c.execute(
                    text(
                        "SELECT account_id,decision_scope,producer_id,config_version,"
                        "generation,state FROM fao.arch_producer_binding WHERE account_id::text=:account "
                        "AND decision_scope='main-lh-i-simulation'"
                    ),
                    params,
                )
                .mappings()
                .one()
            )
            assert producer["producer_id"] == "internal-main"
            assert producer["config_version"] == params["config"] and producer["generation"] == 3
            assert producer["state"] == "ACTIVE", "ORIGINAL_LIVE_BASELINE_REQUIRED"
            row = (
                c.execute(
                    text("""SELECT t.run_id,t.recorded_at,t.content->'input' input,
                a.content snapshot,a.content_sha256 snapshot_sha256
                FROM agent_shadow.expert_trace t JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id)
                JOIN agent_shadow.artifact a ON a.run_id=t.run_id AND a.kind='SNAPSHOT'
                WHERE r.trigger_payload->>'decision_scope'='main-lh-i-simulation'
                  AND r.trigger_payload->>'account_id' IN (:account,:typed)
                  AND t.task_key='main_select'
                  AND a.content->>'account_id' IN (:account,:typed)
                  AND a.content->>'instrument'='DCE.LH2701'
                  AND a.content->>'source'='qualified_ram_q4_bid_ask_quotes'
                  AND EXISTS (SELECT 1 FROM agent_shadow.expert_trace pc
                    WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim'
                      AND pc.content->'producer_claim'->>'account_id'=:account
                      AND pc.content->'producer_claim'->>'decision_scope'='main-lh-i-simulation'
                      AND pc.content->'producer_claim'->>'producer_id'='internal-main'
                      AND pc.content->'producer_claim'->>'config_version'=:config
                      AND pc.content->'producer_claim'->>'generation'='3')
                ORDER BY t.recorded_at DESC LIMIT 1"""),
                    params,
                )
                .mappings()
                .one()
            )
            return {**dict(row), "read_snapshot": snapshot_metadata, "producer": producer}
    finally:
        engine.dispose()


def plan(policy):
    assert CANDIDATE in Path(expert.__file__).resolve().parents, "CANDIDATE_IMPORT_REQUIRED"
    installed = read(ROOT / ".runtime/maint004/installed.json")
    baseline = read(HERE.parent / "baseline.json")
    assert installed["config_version"] == baseline["config"]["config_version"]
    policy_data = read(policy)
    assert {k: v for k, v in policy_data.items() if k != "strategy_data_contracts"} == read(
        Path(installed["execution_policy"])
    ), "ORIGINAL_POLICY_FIELDS_CHANGED"
    registry = StrategyDataRegistry.from_policy(policy_data)
    assert registry.contracts, "IMPLEMENTER_FINAL_POLICY_REQUIRED"
    for contract in registry.contracts:
        assert contract.strategy_ref == installed["strategy_ref"]
        assert contract.decision_scope == installed["decision_scope"]
        assert contract.instrument in installed["instruments"]
    sources = {}
    for key, name, cls in [
        ("expert_registry", "experts.json", expert.ExpertProfile),
        ("full_phase_registry", "full.json", full.FullPhaseProfile),
    ]:
        sources[name] = read(Path(installed[key]))
        for role, entry in sources[name]["profiles"].items():
            assert digest(cls(**entry["config"]).payload()) == entry["qualification"]["profile_sha256"], (
                "OLD_RECEIPT_INVALIDATED_BY_CANDIDATE:" + role
            )
    changes = [
        role
        for role, entry in sources["experts.json"]["profiles"].items()
        if expert.prompt(role, 6) != expert.prompt(role, entry["config"]["revision"])
    ]
    assert set(changes) == set(ROLES), "REVIEW_EXACT_NEW_PROMPT_ROLES"
    source = frozen_input()
    return installed, sources, registry, source


def prepare(policy):
    installed, sources, registry, source = plan(policy)
    context = copy.deepcopy(source["input"])
    snapshot = copy.deepcopy(source["snapshot"])
    assert digest(snapshot) == source["snapshot_sha256"]
    snapshot["qualification_scope"] = "HISTORICAL_QUALIFICATION_INPUT_NOT_LIVE"
    snapshot["qualification_origin"] = {
        "run_id": str(source["run_id"]),
        "snapshot_sha256": source["snapshot_sha256"],
        "recorded_at": str(source["recorded_at"]),
    }
    source_ref = expert.ref_id(
        expert._ref(ArtifactKind.MARKET_SNAPSHOT, snapshot, RecordedAt.parse(snapshot["snapshot_at"]))
    )
    previous_source = context["source_ref"]
    context.update(
        snapshot=snapshot,
        source_ref=source_ref,
        allowed_refs=[source_ref] + [r for r in context["allowed_refs"] if r != previous_source],
        qualification_scope="HISTORICAL_QUALIFICATION_INPUT_NOT_LIVE",
        usage_limitation="Engineering profile qualification only; original times are preserved. "
        "NO_TRADE/DEFER is acceptable. No current freshness or execution proof.",
    )
    entries = [
        {"binding": c.binding, "assessment": registry.assess(c.binding, snapshot)}
        for c in registry.contracts
        if c.instrument == snapshot["instrument"]
    ]
    assert len(entries) == 1, "ONE_EXACT_LH_QUALIFICATION_CONTRACT_REQUIRED"
    context["strategy_data_registry"] = entries
    context["strategy_data_assessment"] = entries[0]["assessment"]
    for name, data in sources.items():
        data.pop("activation", None)
        write_new(HERE / name, data)
    write_new(HERE / "qualification-context.json", context)
    for role in ROLES:
        role_context = copy.deepcopy(context)
        if role != "main_select":
            role_context["selected_research_binding"] = entries[0]["binding"]
        write_new(HERE / f"qualification-context-{role}.json", role_context)
    write_new(HERE / "execution-policy.json", read(policy))
    write_new(
        HERE / "preparation.json",
        {
            "state": "CANDIDATE_ONLY_NOT_QUALIFIED_OR_INSTALLED",
            "roles": list(ROLES),
            "preserved_receipts": 9,
            "source_run_id": str(source["run_id"]),
            "original_snapshot_at": snapshot["snapshot_at"],
            "original_as_of": context["as_of"],
            "read_snapshot": source["read_snapshot"],
            "producer": source["producer"],
            "new_source_ref": source_ref,
            "new_snapshot_sha256": digest(snapshot),
            "policy_file_sha256": hashlib.sha256(policy.read_bytes()).hexdigest(),
            "development_model": "GPT-6.1 Sol",
            "development_effort": "medium",
            "provider_metadata": "NOT_EXPOSED",
            "product_model": "gpt-6.1-sol",
            "product_effort": "low",
        },
    )


def summarize():
    result = []
    for name, cls, invoke in [
        ("experts.json", expert.ExpertProfile, expert.invoke),
        ("full.json", full.FullPhaseProfile, full.invoke),
    ]:
        current = read(HERE / name)
        original = read(ROOT / ".runtime/maint004" / name)
        for role, entry in current["profiles"].items():
            q = entry["qualification"]
            assert digest(q["input"]) == q["input_sha256"]
            assert digest(cls(**entry["config"]).payload()) == q["profile_sha256"]
            replay = invoke(cls(**entry["config"]), q["input"], lambda request: q["provider_receipt"])
            assert replay["status"] == "COMPLETED" and replay["output"] == q["output"]
            changed = name == "experts.json" and role in ROLES
            if changed:
                assert entry["config"]["revision"] == 6
                assert q["input"] == read(HERE / f"qualification-context-{role}.json")
            else:
                assert entry == original["profiles"][role], "PRESERVED_RECEIPT_CHANGED"
            result.append(
                {
                    "registry": name,
                    "role": role,
                    "revision": entry["config"]["revision"],
                    "receipt": "NEW" if changed else "EXACT_PRESERVED",
                    "status": q["status"],
                    "profile_sha256": q["profile_sha256"],
                    "usage": q["provider_receipt"].get("usage"),
                }
            )
    return {"state": "ALL_14_CURRENT_RECEIPTS_REPLAYED", "new_count": 5, "preserved_count": 9, "roles": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("preflight", "prepare", "qualify", "summary"))
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--role", choices=ROLES)
    args = parser.parse_args()
    if args.stage in ("preflight", "prepare"):
        assert args.policy, "--policy MUST COME FROM IMPLEMENTER"
        _, _, _, source = plan(args.policy)
        print(
            json.dumps(
                {
                    "state": "READ_ONLY_PREFLIGHT",
                    "new_roles": ROLES,
                    "new_count": 5,
                    "source_run_id": str(source["run_id"]),
                    "snapshot_at": source["snapshot"]["snapshot_at"],
                }
            )
        )
        if args.stage == "prepare" and args.apply:
            prepare(args.policy)
    elif args.stage == "qualify":
        assert args.role, "ONE_EXPLICIT_ROLE_PER_CALL_REQUIRED"
        print(
            json.dumps(
                {"state": "QUALIFICATION_PLANNED", "role": args.role, "provider_call": args.apply, "revision": 6}
            )
        )
        if args.apply:
            from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport

            path = HERE / "experts.json"
            data = read(path)
            profile = expert.ExpertProfile(**{**data["profiles"][args.role]["config"], "revision": 6})
            context = read(HERE / f"qualification-context-{args.role}.json")
            receipt = expert.invoke(profile, context, OfficialCodexAppServerTransport(codex_bin=profile.runner_binary))
            # Every attempt is immutable, including failure; never replace failed evidence.
            import uuid

            write_new(HERE / f"qualification-{args.role}-{uuid.uuid4().hex}.json", receipt)
            if receipt["status"] != "COMPLETED":
                raise SystemExit("QUALIFICATION_FAILED_EVIDENCE_PRESERVED")
            data["profiles"][args.role] = {"config": receipt["profile"]["config"], "qualification": receipt}
            path.write_text(json.dumps(data, indent=2) + "\n")
    else:
        value = summarize()
        print(json.dumps(value))
        if args.apply:
            write_new(HERE / "qualification-summary.json", value)


if __name__ == "__main__":
    main()
