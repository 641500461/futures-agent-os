"""Reproduce the five historical failures' available causal evidence, read-only."""

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
import subprocess

from sqlalchemy import create_engine, text

BASE = Path("evidence/arch-008/2026-11-04")
raw = json.loads(Path(".runtime/arch008-private/2026-11-04/close-readback-raw.json").read_text())
assessment = json.loads((BASE / "assessment.json").read_text())
registry = json.loads(Path(".runtime/arch007-expert-profiles.json").read_text())
qualified = registry["profiles"]["main_select"]["qualification"]["profile"]
launcher = Path(qualified["config"]["runner_binary"])
effective = (launcher.resolve().parent / "../CodexCLI.app/Contents/MacOS/codex").resolve()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


out = {
    "task": "ARCH-008",
    "repair_status": "SOURCE_TESTED_REVIEW_AND_INSTALL_PENDING",
    "overall_acceptance": "PENDING",
    "historical_faults_preserved": True,
    "implementation": {
        "assigned_model": "GPT-6.1 Sol",
        "assigned_reasoning_effort": "medium",
        "provider_model_metadata": "NOT_EXPOSED",
        "identity": "/root/arch008_repair",
    },
    "observed_at": datetime.now(UTC).isoformat(),
    "production_writes": False,
    "provider_calls": False,
    "runner": {
        "qualified_version": qualified["runner_version"],
        "qualified_launcher_sha256": qualified["runner_binary_sha256"],
        "current_version": subprocess.check_output([str(launcher), "--version"], text=True, timeout=2).strip(),
        "current_launcher_sha256": sha(launcher),
        "launcher_bytes": launcher.stat().st_size,
        "effective_path": str(effective),
        "effective_sha256": sha(effective),
        "effective_bytes": effective.stat().st_size,
        "effective_mtime_utc": datetime.fromtimestamp(effective.stat().st_mtime, UTC).isoformat(),
        "mechanism": "The unchanged shell launcher execs a mutable relative Mach-O. Exact version comparison correctly rejected changed runtime; wrapper hash alone did not identify delegated executable.",
    },
    "failures": [],
    "limitations": [
        "Historical exceptions omitted messages and stack frames; precise historical exception stage is inferred from stored artifacts and frozen control flow, not recovered from a stack trace.",
        "The 09:01 pre-provider TimeoutExpired has no saved command/stderr. The only TimeoutExpired-producing subprocess on the zero-trace path is the 2-second runner --version probe. No evidence supports calling it an LLM generation timeout.",
        "The three zero-trace ValueErrors omit their text. Qualification mismatch is strongly supported by the same Main binding, persistent changed runner version, timing after the explicit regime mismatch, and offline reproduction; it is not a recovered historical message.",
        "Source tests do not repair historical records, requalify runtime, or prove field trade/learning acceptance.",
    ],
}
for item in assessment["summary"]["technical_failures"]:
    rid = item["run_id"]
    artifact = next(
        row["content"] for row in raw["artifacts"] if str(row["run_id"]) == rid and row["kind"] == "OPPORTUNITY_SCAN"
    )
    traces = artifact.get("traces", {})
    detail = {
        **item,
        "started_at": artifact.get("started_at"),
        "finished_at": artifact.get("finished_at"),
        "stored_roles": sorted(traces),
        "binding_roles": sorted(artifact.get("bindings", {})),
        "stored_runner_versions": {role: trace["profile"]["runner_version"] for role, trace in traces.items()},
    }
    if item["failure_code"] == "TimeoutExpired":
        detail.update(
            cause="PRE_PROVIDER_RUNNER_VERSION_PROBE_TIMEOUT",
            confidence="CONTROL_FLOW_INFERENCE",
            repair="One bounded retry for TimeoutExpired only; persistent failure records RUNNER_VERSION_PROBE_TIMEOUT and role/stage, no provider call.",
        )
    elif item["failure_code"] == "PROFILE_CHANGED":
        detail.update(
            cause="EXACT_QUALIFICATION_DRIFT_AFTER_MAIN_BEFORE_REGIME",
            confidence="EXPLICIT_SPECIALIST_ERROR_AND_STORED_MAIN_BINDING",
            repair="Preserve first role-specific qualification failure; bind effective executable bytes as well as version. Reject drift until new exact qualification and activation.",
        )
    else:
        detail.update(
            cause="PRE_PROVIDER_MAIN_QUALIFICATION_DRIFT",
            confidence="CONTROL_FLOW_AND_CONTINUING_DRIFT_INFERENCE",
            repair="Typed EXPERT_QUALIFICATION_CHANGED before provider, with role/stage. Fresh exact qualifications and pinned runner required for live recovery.",
        )
    out["failures"].append(detail)
engine = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
)
with engine.connect() as conn:
    conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    out["current_readback"] = {"read_only": conn.execute(text("show transaction_read_only")).scalar_one()}
    for key, query in {
        "producer": "select producer_id,generation,state,config_version from fao.arch_producer_binding",
        "control": "select paused,stop_token is not null as stop_fence_present from fao.grok_operator_control",
        "service": "select status,heartbeat_at,last_quote_at from fao.grok_simulation_service",
        "economics": "select cash,realized_pnl,fees,daily_trading_date from fao.grok_simulation_account",
    }.items():
        out["current_readback"][key] = [dict(row) for row in conn.execute(text(query)).mappings()]
# Preserve complete audit values locally; public evidence uses readable digest prefixes.
private_raw = Path(".runtime/arch008-repair/diagnosis-raw.json")
private_raw.write_text(json.dumps(out, indent=2, default=str) + "\n")
out = json.loads(
    re.sub(
        r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", lambda match: match.group(0)[:7] + "…", json.dumps(out, default=str)
    )
)
out["public_digest_format"] = "Seven hexadecimal characters plus ellipsis; complete values in private raw evidence."
out["exact_private_record"] = str(private_raw)
out["exact_runner_lookup"] = ".runtime/arch008-repair/pinned-runner.json"
print(json.dumps(out, indent=2, default=str))
