"""Replay six field receipts and qualify the 50k profile in an isolated source tree.

Run from the repository root with PYTHONPATH=.runtime/arch008-synth50-candidate/src.
Without --qualify this only reads the local database and replays stored receipts.
With --qualify it makes one bounded provider call on the largest captured input.
Private candidate artifacts stay under .runtime.
"""

import argparse
from collections.abc import Mapping
from dataclasses import replace
import json
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.runtime_versions import runtime_manifest, runtime_versions

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
CANDIDATE = ROOT / ".runtime/arch008-synth50-candidate"
OUTPUT = CANDIDATE / "qualification"
BASELINE = HERE / "release"
ROLE = "main_synthesize"
CAP = 50_000


def read(path: Path):
    return json.loads(path.read_text())


def write(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def trace_rows():
    baseline = read(HERE.parent / "morning-analysis-diagnosis/readback.json")
    expected = {entry["run_id"]: entry for entry in baseline["synthesis"] if entry["failure_code"] == "ValueError"}
    assert len(expected) == 6
    engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp", hide_parameters=True)
    try:
        with engine.connect() as conn, conn.begin():
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout='10s'"))
            rows = (
                conn.execute(
                    text("""
                SELECT run_id::text run_id, recorded_at, content_sha256, content
                FROM agent_shadow.expert_trace WHERE task_key=:role AND run_id::text=ANY(:ids)
                ORDER BY recorded_at
            """),
                    {"role": ROLE, "ids": list(expected)},
                )
                .mappings()
                .all()
            )
        assert len(rows) == 6
        assert all(row["content_sha256"] == expected[row["run_id"]]["content_sha256"] for row in rows)
        return rows
    finally:
        engine.dispose()


def run(qualify: bool):
    installed = read(BASELINE / "baseline-installed.json")
    experts_path = BASELINE / "baseline-experts.json"
    full, policy = (BASELINE / name for name in ("baseline-full.json", "baseline-policy.json"))
    registry = read(experts_path)
    old_profile = ExpertProfile(**registry["profiles"][ROLE]["config"])
    profile = replace(old_profile, max_tokens=CAP)
    before, after = old_profile.payload(), profile.payload()
    assert old_profile.max_tokens == 32_000 and after["model_budget_policy"]["max_total_tokens"] == CAP
    for key in ("prompt_sha256", "schema_sha256", "toolset_sha256", "runner_executable_sha256"):
        assert before[key] == after[key]
    old_manifest = runtime_manifest(experts_path, full, policy)
    assert digest(old_manifest) == installed["qualified_run_versions"][0]

    rows = trace_rows()
    proofs = []
    for row in rows:
        trace = row["content"]
        context, receipt = trace["input"], trace["provider_receipt"]
        assert trace["profile_sha256"] == digest(before)
        assert trace["input_sha256"] == digest(context)
        assert 32_000 < receipt["usage"]["totalTokens"] <= CAP
        outcomes = [
            invoke(item, context, lambda _: receipt, profile_payload=payload)
            for item, payload in ((old_profile, before), (profile, after))
        ]
        proofs.append(
            {
                "run_id": row["run_id"],
                "instrument": context["snapshot"]["instrument"],
                "recorded_at": str(row["recorded_at"]),
                "trace_sha256": row["content_sha256"],
                "total_tokens": receipt["usage"]["totalTokens"],
                "old_status": outcomes[0]["status"],
                "new_status": outcomes[1]["status"],
                "new_failure_code": outcomes[1].get("failure_code"),
                "validated_decision": (outcomes[1].get("output") or {}).get("decision"),
            }
        )
    print(json.dumps(proofs, ensure_ascii=False), flush=True)
    assert all(item["old_status"] == "DEFERRED" and item["new_status"] == "COMPLETED" for item in proofs)
    write(HERE / "receipt-replay.json", proofs)
    if not qualify:
        return

    row = max(rows, key=lambda row: row["content"]["provider_receipt"]["usage"]["totalTokens"])
    context = row["content"]["input"]
    assert context["snapshot"]["purpose"] == "RESEARCH"
    OUTPUT.mkdir(parents=True, exist_ok=True, mode=0o700)
    receipt_path = OUTPUT / "qualification.json"
    if receipt_path.exists():
        raise FileExistsError(receipt_path)
    calls = 0

    def provider(request: Mapping[str, object]):
        nonlocal calls
        calls += 1
        assert calls == 1
        return OfficialCodexAppServerTransport(codex_bin=profile.runner_binary)(request)

    receipt = invoke(profile, context, provider, profile_payload=after)
    write(receipt_path, receipt)
    detail = {
        key: receipt.get(key)
        for key in (
            "status",
            "failure_code",
            "profile_sha256",
            "input_sha256",
            "started_at",
            "finished_at",
            "deadline",
            "budget",
        )
    }
    detail.update(
        {
            "source_run_id": row["run_id"],
            "provider_calls": calls,
            "receipt_sha256": digest(receipt),
            "product_model": profile.model,
            "product_reasoning_effort": profile.effort,
            "usage": (receipt.get("provider_receipt") or {}).get("usage"),
            "decision": (receipt.get("output") or {}).get("decision"),
        }
    )
    write(HERE / "qualification-summary.json", detail)
    print(json.dumps(detail, ensure_ascii=False), flush=True)
    if receipt["status"] != "COMPLETED":
        raise RuntimeError("Main synthesis qualification did not complete")

    candidate_experts = OUTPUT / "experts.json"
    registry.pop("activation")
    registry["profiles"][ROLE] = {"config": after["config"], "qualification": receipt}
    write(candidate_experts, registry)
    after_manifest = runtime_manifest(candidate_experts, full, policy)
    assert [
        key
        for key in old_manifest["profiles"]["research"]
        if old_manifest["profiles"]["research"][key] != after_manifest["profiles"]["research"][key]
    ] == [ROLE]
    assert old_manifest["profiles"]["full_plan"] == after_manifest["profiles"]["full_plan"]
    assert old_manifest["execution_policy_sha256"] == after_manifest["execution_policy_sha256"]
    print("candidate_bundle", runtime_versions(candidate_experts, full, policy))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qualify", action="store_true")
    run(parser.parse_args().qualify)
