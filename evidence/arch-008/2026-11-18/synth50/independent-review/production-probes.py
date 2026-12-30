"""Independent forced read-only production snapshot; no provider/source IPC/service writes."""

import json
import hashlib
import argparse
from pathlib import Path
from datetime import datetime
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.adapters.grok_service_control import LaunchdServiceControl

ROOT = Path.cwd()
BASE = ROOT / "evidence/arch-008/2026-11-18/synth50"
HERE = BASE / "independent-review"
REL = BASE / "release"


def read(p):
    return json.loads(Path(p).read_text())


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--expect-resumed", action="store_true")
    a = p.parse_args()
    m = read(REL / "manifest.reviewed.json")
    old = read(REL / "baseline-installed.json")
    cfg = read(ROOT / ".runtime/maint004/installed.json")
    assert (
        digest(cfg) == m["new_config_digest"]
        and cfg["config_version"] == "2fda451dc8df7ce909ef2f1c59991ef044d621b1a62f248669e05a1c402ee0b9"
    )
    assert {
        k: v for k, v in cfg.items() if k not in ["binding_version", "qualified_run_versions", "config_version"]
    } == {k: v for k, v in old.items() if k not in ["binding_version", "qualified_run_versions", "config_version"]}
    for name, h in m["helper_hashes"].items():
        assert sha(REL / name) == h
    for name, h in m["unchanged_files"].items():
        assert sha(ROOT / name) == h
    for key in [
        "real_synthesis_qualification_artifact",
        "independent_source_review",
        "independent_qualification_review",
        "independent_complete_release_review",
        "isolated_sql_full_lifecycle_evidence",
    ]:
        assert sha(m[key]["path"]) == m[key]["sha256"]
    preserved = []
    for name in ["experts", "full"]:
        now = read(ROOT / ".runtime/maint004" / f"{name}.json")
        candidate = read(m["files"][f".runtime/maint004/{name}.json"]["source"])
        assert now["profiles"] == candidate["profiles"]
        baseline = read(REL / f"baseline-{name}.json")
        for role, entry in now["profiles"].items():
            if role != "main_synthesize":
                assert entry == baseline["profiles"][role]
                preserved.append(name + ":" + role)
        activation = now["activation"]
        assert activation["installed_authority"]["binding_version"] == 5 and datetime.fromisoformat(
            activation["active_until"]
        ) == datetime.fromisoformat("2026-12-11T00:00:00+08:00")
    assert len(preserved) == 13
    for name in [
        "src/futures_agent_os/agent_orchestration/arch_experts.py",
        "src/futures_agent_os/agent_orchestration/arch_model_budget.py",
        "tests/contract/test_arch008_synthesis_budget.py",
    ]:
        assert sha(ROOT / name) == m["files"][name]["sha256"]
    bundle = runtime_versions(
        Path(cfg["expert_registry"]), Path(cfg["full_phase_registry"]), Path(cfg["execution_policy"])
    )
    assert bundle == m["bundle"]
    service = LaunchdServiceControl(label=m["label"], plist=Path(m["plist"])).status()
    assert service["running"] and service["pid"] == 73549
    engine = create_engine(m["db_url"], hide_parameters=True)
    with engine.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        c.execute(text("SET LOCAL statement_timeout='10s'"))

        def rows(sql, **params):
            return [dict(r) for r in c.execute(text(sql), params).mappings()]

        cutoff = rows("SELECT clock_timestamp() now")[0]["now"]
        settings = rows(
            "SELECT current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
        )[0]
        assert settings == {"read_only": "on", "isolation": "repeatable read"}
        control = rows(
            "SELECT paused,stop_token IS NOT NULL fenced,request_id,updated_at FROM fao.grok_operator_control WHERE singleton"
        )[0]
        producer = rows(
            "SELECT producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE account_id::text=:a AND decision_scope=:s",
            a=m["account_id"],
            s=m["scope"],
        )
        assert len(producer) == 1 and producer[0] == {
            "producer_id": "internal-main",
            "generation": 9,
            "state": "ACTIVE",
            "config_version": cfg["config_version"],
        }
        mode = rows(
            "SELECT * FROM fao.autonomy_mode_binding WHERE binding_id::text=:i AND version IN(4,5) ORDER BY version",
            i=cfg["binding_id"],
        )
        assert len(mode) == 2
        changed = {k for k in mode[0] if mode[0][k] != mode[1][k]}
        assert changed <= {
            "version",
            "run_versions_sha256",
            "binding_sha256",
            "recorded_at",
            "qualified_artifact_ref",
            "transition_reason",
            "transition_actor",
            "evidence_ref",
        }
        assert (
            mode[1]["expires_at"] == datetime.fromisoformat("2026-12-11T00:00:00+08:00")
            and mode[1]["scope_snapshot"] == mode[0]["scope_snapshot"]
        )
        commands = rows(
            "SELECT request_id,command,payload,status,submitted_at,processed_at,error_code FROM fao.grok_operator_command WHERE request_id IN(:p,:r) ORDER BY submitted_at",
            p=m["pause_request"],
            r=m["resume_request"],
        )
        assert commands[0]["command"] == "pause" and commands[0]["status"] == "COMPLETED"
        economics = {}
        for name in ["account", "order", "fill", "ledger", "lot"]:
            economics[name] = rows(
                "SELECT count(*) n,md5(coalesce(string_agg(row_to_json(t)::text,E'\\n' ORDER BY row_to_json(t)::text),'')) fingerprint FROM fao.grok_simulation_"
                + name
                + " t"
            )[0]
        assert economics == read(BASE / "before-economics.json")["economics"]
        health = rows("SELECT status,heartbeat_at FROM fao.grok_simulation_service WHERE singleton")
        outages = rows("SELECT count(*) n FROM fao.grok_simulation_outage WHERE ended_at IS NULL")[0]
        calls = rows(
            """SELECT r.run_id,r.created_at,r.trigger_origin,r.trigger_payload->>'instrument' instrument,t.task_key,t.recorded_at,t.content_sha256,t.content->>'status' status,t.content->>'failure_code' failure_code,t.content->>'profile_sha256' profile_sha256,t.content->'budget'->'tokens' cap,t.content->'provider_receipt'->'usage'->'totalTokens' total_tokens,t.content->'output'->>'decision' decision FROM agent_checkpoint.v3_autonomy_workflow_run r JOIN agent_shadow.expert_trace t USING(run_id) WHERE r.created_at>=CAST(:since AS timestamptz) AND r.trigger_origin IN('SCHEDULE','MARKET') AND r.trigger_payload->>'decision_scope'=:s AND r.trigger_payload->>'account_id' IN(:a,:typed) AND t.task_key IN('main_select','strategy','main_synthesize') AND EXISTS(SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim' AND pc.content->'producer_claim'->>'config_version'=:config AND pc.content->'producer_claim'->>'generation'='9') ORDER BY t.recorded_at""",
            since="2026-11-18T03:02:30+00:00",
            s=m["scope"],
            a=m["account_id"],
            typed="simulation_account_" + m["account_id"],
            config=cfg["config_version"],
        )
        if a.expect_resumed:
            assert not control["paused"] and not control["fenced"] and control["request_id"] == m["resume_request"]
            assert (
                len(commands) == 2
                and commands[1]["command"] == "resume"
                and commands[1]["status"] == "COMPLETED"
                and commands[1]["payload"] == {}
            )
            resumed_at = commands[1]["processed_at"]
            post = [r for r in calls if r["created_at"] >= resumed_at]
        else:
            resumed_at = None
            post = []
        synth = read(ROOT / ".runtime/maint004/experts.json")["profiles"]["main_synthesize"]["qualification"][
            "profile_sha256"
        ]
        assert all(
            r["cap"] == 50000 and r["profile_sha256"] == synth for r in calls if r["task_key"] == "main_synthesize"
        )
        result = {
            "status": "PASS_PRODUCTION_RESUMED_SNAPSHOT"
            if a.expect_resumed
            else "PASS_PRE_RESUME_SNAPSHOT_NOT_OUTCOME",
            "cutoff": cutoff,
            "settings": settings,
            "manifest_sha256": sha(REL / "manifest.reviewed.json"),
            "config_version": cfg["config_version"],
            "bundle": bundle,
            "preserved13": preserved,
            "mode_changed_fields": sorted(changed),
            "original_scope_snapshot_sha256": digest(mode[0]["scope_snapshot"]),
            "authority_expires_at": mode[1]["expires_at"],
            "control": control,
            "producer": producer,
            "commands": commands,
            "service_launch": service,
            "service_health": health,
            "open_outages": outages["n"],
            "economics": economics,
            "economics_exact_before": True,
            "resumed_at": resumed_at,
            "ordinary_current_generation_calls": calls,
            "ordinary_postresume_calls": post,
            "natural_synthesis_postresume": len([r for r in post if r["task_key"] == "main_synthesize"]),
            "production_writes": 0,
            "new_provider_calls": 0,
        }
    engine.dispose()
    path = HERE / ("production-resumed-snapshot.json" if a.expect_resumed else "production-pre-resume-snapshot.json")
    path.write_text(json.dumps(result, default=str, ensure_ascii=False, indent=2) + "\n")
    print(path)


if __name__ == "__main__":
    main()
