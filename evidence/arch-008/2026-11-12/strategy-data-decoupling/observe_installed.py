"""Exact installed LH/I binding/read-only source observation. No models or writes."""

from pathlib import Path
from datetime import datetime, UTC
import json
import hashlib
import subprocess
import os
import re
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions

ROOT = Path(__file__).resolve().parents[4]
OUT = Path(__file__).resolve().parent


def main():
    deploy = json.loads((OUT / "deployment.json").read_text())
    baseline = json.loads((OUT / "baseline.json").read_text())
    cfg = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    bundle = runtime_versions(*(Path(cfg[k]) for k in ("expert_registry", "full_phase_registry", "execution_policy")))
    log = []
    for line in Path(deploy["log"]).read_bytes()[deploy["log_offset"] :].decode(errors="replace").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if any(
            k in item
            for k in (
                "startup_identity_sources",
                "main_runtime",
                "main_runtime_error",
                "consumer_error",
                "canonical_review_error",
                "legacy_pilot_review_error",
            )
        ):
            log.append(item)
    result = {
        "observed_at": datetime.now(UTC).isoformat(),
        "config_version": cfg["config_version"],
        "binding_version": cfg["binding_version"],
        "runtime_bundle": bundle,
        "startup_markers": log,
        "execution_readiness": "PENDING_NEXT_FRESH_NATURAL_SESSION",
    }
    raw = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{deploy['label']}"], capture_output=True, text=True)
    match = re.search(r"^\s*pid = (\d+)\s*$", raw.stdout, re.M)
    result["observed_pid"] = int(match.group(1)) if match else None
    with create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp").connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        result["snapshot"] = dict(
            c.execute(
                text(
                    "SELECT now() cutoff,current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
                )
            )
            .mappings()
            .one()
        )
        result["service"] = [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT status,started_at,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"
                )
            ).mappings()
        ]
        result["control"] = [
            dict(r)
            for r in c.execute(
                text("SELECT paused,stop_token IS NOT NULL fenced FROM fao.grok_operator_control WHERE singleton")
            ).mappings()
        ]
        result["producer"] = [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT producer_id,state,generation,config_version FROM fao.arch_producer_binding WHERE decision_scope='main-lh-i-simulation'"
                )
            ).mappings()
        ]
        result["mode"] = [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT version,run_versions_sha256,scope_sha256,expires_at FROM fao.autonomy_mode_binding WHERE binding_id=:id ORDER BY version DESC LIMIT 1"
                ),
                dict(id=cfg["binding_id"]),
            ).mappings()
        ]
        result["economic_fingerprints"] = {
            table: dict(
                c.execute(
                    text(
                        f"SELECT count(*) n,md5(COALESCE(string_agg(row_to_json(t)::text, E'\\n' ORDER BY row_to_json(t)::text),'')) fingerprint FROM {table} t"
                    )
                )
                .mappings()
                .one()
            )
            for table in baseline["fingerprints"]
        }
        result["new_generation_model_calls"] = c.execute(
            text(
                "SELECT count(*) FROM agent_shadow.expert_trace t JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id) WHERE t.content->>'implementation_kind'='LLM_PROVIDER' AND r.trigger_payload->>'decision_scope'='main-lh-i-simulation' AND EXISTS(SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim' AND pc.content->'producer_claim'->>'config_version'=:cfg)"
            ),
            dict(cfg=cfg["config_version"]),
        ).scalar_one()
    result["economic_unchanged"] = result["economic_fingerprints"] == baseline["fingerprints"]
    result["ag_files_unchanged"] = all(
        hashlib.sha256((ROOT / p).read_bytes()).hexdigest() == sha for p, sha in deploy["ag_file_hashes"].items()
    )
    result["exact_bundle_consistent"] = (
        cfg["qualified_run_versions"] == [bundle]
        and result["mode"][0]["run_versions_sha256"] == bundle
        and result["producer"][0]["config_version"] == cfg["config_version"]
    )
    (OUT / "installed-observation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    print(
        json.dumps(
            {
                k: result[k]
                for k in (
                    "observed_at",
                    "observed_pid",
                    "startup_markers",
                    "service",
                    "control",
                    "producer",
                    "economic_unchanged",
                    "ag_files_unchanged",
                    "exact_bundle_consistent",
                    "new_generation_model_calls",
                )
            },
            ensure_ascii=False,
            default=str,
        )
    )


if __name__ == "__main__":
    main()
