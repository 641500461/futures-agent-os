"""ISOLATED_SYNTHETIC fixtures; historical receipts rebound for SQL only.

Nothing here is a new real qualification, activation or field trading result.
"""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import hashlib
import importlib.util
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
from uuid import UUID, uuid4

from sqlalchemy import text

from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_shadow import canonical, digest
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.decision import (
    ApprovalAction,
    AutonomyMode,
    AutonomyModeBinding,
    BindingStatus,
    MandateScope,
    MandateStatus,
    SimulationAutonomyMandate,
)
from futures_agent_os.decision.producer_fence import transition
from futures_agent_os.shared_kernel import EntityId, RecordedAt

HERE = Path(__file__).resolve().parent
PROJECT = Path("/Users/qiu/work/futures-agent-os")
CANDIDATE = PROJECT / ".runtime/arch008-synth50-candidate"
CUTOFF = datetime.fromisoformat("2026-12-10T16:00:00+00:00")


def module():
    spec = importlib.util.spec_from_file_location("arch008_phase_controller_sql_test", HERE / "controller.py")
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def reset(engine):
    with engine.begin() as c:
        # Dedicated database only; setup removes fixture-owned records, never live state.
        for table in [
            "agent_shadow.artifact",
            "agent_shadow.expert_trace",
            "agent_checkpoint.v3_autonomy_workflow_run",
            "fao.arch_legacy_work_transfer",
            "fao.arch_producer_history",
            "fao.arch_producer_strategy",
            "fao.arch_producer_binding",
            "fao.autonomy_mode_binding",
            "fao.simulation_autonomy_mandate",
            "fao.grok_operator_command",
            "fao.grok_operator_control",
            "fao.grok_simulation_account",
            "fao.grok_simulation_service",
            "fao.grok_simulation_outage",
        ]:
            c.execute(text("TRUNCATE " + table + " CASCADE"))


def seed_authority(engine, config, old_bundle):
    now = datetime.now(UTC)
    created = RecordedAt.from_datetime(now - timedelta(minutes=2))
    until = RecordedAt.from_datetime(CUTOFF)
    account = EntityId.parse(config["account_id"])
    scope = MandateScope(
        account,
        ("DCE.I2701", "DCE.LH2701"),
        (config["strategy_ref"],),
        ("provider-day-1", "provider-day-2", "provider-day-3", "provider-observed-night-1"),
        frozenset({ApprovalAction.OPEN}),
        Decimal("1"),
        "risk://fixture-phase",
        "notify://fixture-phase",
        "escalate://fixture-phase",
    )
    mandate = SimulationAutonomyMandate(
        EntityId("mandate", UUID(config["mandate_id"])), 1, MandateStatus.ACTIVE, scope, until, created, "user:fixture"
    )
    binding = AutonomyModeBinding(
        EntityId("mode_binding", UUID(config["binding_id"])),
        4,
        AutonomyMode.AUTONOMOUS_SIMULATION,
        BindingStatus.ACTIVE,
        account,
        mandate.mandate_id,
        1,
        old_bundle,
        until,
        created,
        scope.sha256,
        "scan://fixture",
        "universe://fixture",
        "qualified://fixture-old-r6-not-new-qualification",
        "FIXTURE_INITIAL",
        "user:fixture",
        "evidence://ISOLATED_SYNTHETIC",
    )
    raw_scope = {
        "account_id": str(account.value),
        "instruments": list(scope.instruments),
        "strategies": list(scope.strategies),
        "sessions": list(scope.sessions),
        "actions": ["OPEN"],
        "quantity_ceiling": "1",
    }
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        PersistentSimulation().initialize(c, account, created)
        c.execute(
            text(
                "INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id) VALUES(TRUE,FALSE,clock_timestamp(),'fixture-initial-control')"
            )
        )
        c.execute(
            text("""INSERT INTO fao.simulation_autonomy_mandate(mandate_id,version,status,simulation_account_id,environment,scope,scope_sha256,risk_policy_ref,notification_policy_ref,escalation_policy_ref,expires_at,recorded_by,authority_sha256,created_at)
        VALUES(:id,1,'ACTIVE',:account,'sim_prod',CAST(:scope AS jsonb),:scopehash,:risk,:notify,:escalate,:until,'user:fixture',:hash,:created)"""),
            {
                "id": mandate.mandate_id.value,
                "account": account.value,
                "scope": json.dumps(raw_scope),
                "scopehash": scope.sha256,
                "risk": scope.risk_constitution_ref,
                "notify": scope.notification_policy_ref,
                "escalate": scope.escalation_policy_ref,
                "until": CUTOFF,
                "hash": mandate.authorization_hash,
                "created": created.value,
            },
        )
        c.execute(
            text("""INSERT INTO fao.autonomy_mode_binding(binding_id,version,mode,binding_status,account_id,mandate_id,mandate_version,run_versions_sha256,binding_sha256,scope_snapshot,scope_sha256,qualified_artifact_ref,expires_at,recorded_at,scan_policy_ref,universe_policy_ref,transition_reason,transition_actor,evidence_ref)
        VALUES(:id,4,'AUTONOMOUS_SIMULATION','ACTIVE',:account,:mandate,1,:bundle,:hash,CAST(:scope AS jsonb),:scopehash,:qualified,:until,:created,:scan,:universe,:reason,:actor,:evidence)"""),
            {
                "id": binding.binding_id.value,
                "account": account.value,
                "mandate": mandate.mandate_id.value,
                "bundle": old_bundle,
                "hash": binding.binding_hash,
                "scope": json.dumps(raw_scope),
                "scopehash": scope.sha256,
                "qualified": binding.qualified_artifact_ref,
                "until": CUTOFF,
                "created": created.value,
                "scan": binding.scan_policy_ref,
                "universe": binding.universe_policy_ref,
                "reason": binding.transition_reason,
                "actor": binding.transition_actor,
                "evidence": binding.evidence_ref,
            },
        )
        for generation in range(7):
            transition(
                c,
                account_id=account.value,
                decision_scope=config["decision_scope"],
                strategies=(config["strategy_ref"],),
                expected_generation=generation,
                producer_id="internal-main",
                config_version=config["config_version"],
                state="ACTIVE",
                evidence_ref="test-only:initial-generations",
            )
    return mandate, binding


def build(tmp_path, engine, url):
    ctlmodule = module()
    root = tmp_path / "repo"
    out = tmp_path / "out"
    out.mkdir()
    root.mkdir()
    shutil.copytree(CANDIDATE / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__"))
    (root / ".venv").symlink_to(PROJECT / ".venv")
    runtime = root / ".runtime/maint004"
    runtime.mkdir(parents=True)
    config = json.loads((HERE / "baseline-installed.json").read_text())
    for k, name in [
        ("expert_registry", "experts"),
        ("full_phase_registry", "full"),
        ("execution_policy", "execution-policy"),
    ]:
        config[k] = str(runtime / (name + ".json"))
    experts = json.loads((HERE / "baseline-experts.json").read_text())
    full = json.loads((HERE / "baseline-full.json").read_text())
    policy = json.loads((HERE / "baseline-policy.json").read_text())
    for name, value in [("experts", experts), ("full", full), ("execution-policy", policy)]:
        (runtime / (name + ".json")).write_text(json.dumps(value, indent=2) + "\n")
    old_bundle = runtime_versions(runtime / "experts.json", runtime / "full.json", runtime / "execution-policy.json")
    assert config["qualified_run_versions"] == [old_bundle]
    (runtime / "installed.json").write_text(json.dumps(config, indent=2) + "\n")
    (runtime / "service.log").write_text("old-log\n")
    seed_authority(engine, config, old_bundle)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    new_experts = deepcopy(experts)
    new_experts.pop("activation", None)
    old = experts["profiles"]["main_synthesize"]
    profile = replace(ExpertProfile(**old["config"]), max_tokens=50000)
    response = deepcopy(old["qualification"]["provider_receipt"])
    response["response_id"] = "SYNTHETIC_SQL_ONLY_" + response["response_id"]
    receipt = invoke(profile, old["qualification"]["input"], lambda request: response)
    assert receipt["status"] == "COMPLETED"
    receipt["fixture_status"] = "SYNTHETIC_SQL_ONLY_NOT_REAL_QUALIFICATION"
    new_experts["profiles"]["main_synthesize"] = {
        "config": dict(receipt["profile"]["config"]),
        "qualification": receipt,
    }
    (candidate / "experts.json").write_text(json.dumps(new_experts, indent=2) + "\n")
    (candidate / "full.json").write_text(json.dumps(full, indent=2) + "\n")
    new_bundle = runtime_versions(
        candidate / "experts.json", candidate / "full.json", runtime / "execution-policy.json"
    )
    assert new_bundle != old_bundle
    original = PROJECT / "src/futures_agent_os/agent_orchestration/arch_experts.py"
    rel = "src/futures_agent_os/agent_orchestration/arch_experts.py"
    (root / rel).write_bytes(original.read_bytes())
    files = {rel: {"source": str(CANDIDATE / rel), "sha256": sha(CANDIDATE / rel), "old_sha256": sha(root / rel)}}
    rel2 = "src/futures_agent_os/agent_orchestration/arch_model_budget.py"
    (root / rel2).write_bytes((PROJECT / rel2).read_bytes())
    files[rel2] = {"source": str(CANDIDATE / rel2), "sha256": sha(CANDIDATE / rel2), "old_sha256": sha(root / rel2)}
    for name in ["experts", "full"]:
        target = f".runtime/maint004/{name}.json"
        files[target] = {
            "source": str(candidate / (name + ".json")),
            "sha256": sha(candidate / (name + ".json")),
            "old_sha256": sha(root / target),
        }
    test = root / "test_installed_no_model.py"
    test.write_text("def test_installed_fixture_only():\n    assert True\n")
    label = "com.qiu.fao.TEST_ONLY.phase"
    plist = tmp_path / "test.plist"
    args = [str(root / ".venv/bin/python"), "-u", str(root / "scripts/TEST_ONLY_no_service.py")]
    plist.write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": args}))
    nxt = {**config, "binding_version": 5, "qualified_run_versions": [new_bundle]}
    nxt["config_version"] = digest({k: v for k, v in nxt.items() if k != "config_version"})
    now = datetime.now(UTC)
    m = {
        "state": "ISOLATED_SYNTHETIC",
        "repository": str(root),
        "output_directory": str(out),
        "db_url": url,
        "label": label,
        "plist": str(plist),
        "plist_sha256": sha(plist),
        "program_arguments": args,
        "generation": 7,
        "binding_version": 4,
        "active_until": CUTOFF.isoformat(),
        "old_installed_sha256": sha(runtime / "installed.json"),
        "helper_hashes": {
            name: sha(HERE / name)
            for name in ["controller.py", "resume_guard.py", "check_candidate.py", "source_guard.py"]
        },
        "files": files,
        "unchanged_files": {".runtime/maint004/execution-policy.json": sha(runtime / "execution-policy.json")},
        "bundle": new_bundle,
        "new_config_digest": digest(nxt),
        "account_id": str(EntityId.parse(config["account_id"]).value),
        "scope": config["decision_scope"],
        "old_control_request": "fixture-initial-control",
        "pause_request": "test-only-phase-pause",
        "resume_request": "test-only-phase-resume",
        "expected_old_pid": 59918,
        "qualified_ref": "qualified://SYNTHETIC_SQL_ONLY_NOT_NEW_REAL_QUALIFICATION",
        "evidence_ref": "evidence://ISOLATED_SYNTHETIC_PHASE_REHEARSAL",
        "installed_tests": [str(test)],
        "resume": {
            "phase_start": (now - timedelta(minutes=1)).isoformat(),
            "phase_end": (now + timedelta(minutes=20)).isoformat(),
        },
    }
    ctl = ctlmodule.Controller(m, isolated=True)
    return ctlmodule, ctl, root, out, new_experts, full


class FakeLaunch:
    def __init__(self, root, scope):
        self.state = "running"
        self.pid = 59918
        self.calls = []
        self.root = root
        self.scope = scope
        self.bootout_polls = 0
        self.new_pid = 71666

    def __call__(self, argv):
        action = argv[1]
        self.calls.append(action)
        if action == "bootout":
            self.state = "terminating"
        elif action == "bootstrap":
            assert self.state == "off"
            self.state = "starting"
            self.pid = self.new_pid
        elif action == "print":
            if self.state == "off":
                return subprocess.CompletedProcess(argv, 113, "", "")
            state = self.state
            if self.state == "terminating":
                self.bootout_polls += 1
                if self.bootout_polls >= 2:
                    self.state = "off"
            if self.state == "starting":
                self.state = "running"
                with (self.root / ".runtime/maint004/service.log").open("a") as f:
                    f.write(
                        json.dumps(
                            {"main_runtime": "STARTED", "scope": self.scope, "instruments": ["DCE.LH2701", "DCE.I2701"]}
                        )
                        + "\n"
                    )
            return subprocess.CompletedProcess(argv, 0, f"\tstate = {state}\n\tpid = {self.pid}\n\truns = 1\n", "")
        else:
            raise AssertionError("REAL_LAUNCH_CONTROL_FORBIDDEN")
        return subprocess.CompletedProcess(argv, 0, "", "")


def seed_sources(engine, ctl, *, missing=None, stale=False):
    now = datetime.now(UTC)
    cutoff = now - timedelta(milliseconds=1)
    if cutoff <= ctl.started_time:
        raise AssertionError("TEST_SOURCE_MUST_FOLLOW_FAKE_PROCESS_START")
    rawfile = next(
        (PROJECT / "evidence/arch-008/2026-11-16/resumed-validation/pre-install-natural-readback/runs").rglob("*.json")
    )
    raw = json.loads(rawfile.read_text())
    base = next(a["content"] for a in raw["artifacts"] if a["kind"] == "SNAPSHOT")
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(
            text(
                """INSERT INTO fao.grok_simulation_service(singleton,status,started_at,heartbeat_at,last_quote_at,updated_at) VALUES(TRUE,'RUNNING',:started,:now,:now,:now) ON CONFLICT(singleton) DO UPDATE SET status='RUNNING',heartbeat_at=:now,last_quote_at=:now,updated_at=:now"""
            ),
            {"started": ctl.started_time, "now": now},
        )
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_agent_worker"))
        for instrument in ["DCE.LH2701", "DCE.I2701"]:
            if instrument == missing:
                continue
            run = uuid4()
            source = deepcopy(base)
            created = ctl.started_time + timedelta(microseconds=1)
            event = cutoff - timedelta(seconds=31 if stale else 1)
            common = {
                "account_id": ctl.config["account_id"],
                "decision_scope": ctl.m["scope"],
                "instrument": instrument,
                "phase_start": ctl.m["resume"]["phase_start"],
                "phase_end": ctl.m["resume"]["phase_end"],
                "trading_date": "2026-11-16",
                "session": "SYNTHETIC_TEST_ONLY",
                "calendar_assumption": None,
                "calendar_source_ref": "tqsdk:quote:observed-source-periods-v2:SYNTHETIC_TEST_ONLY",
            }
            source.update(common)
            source.update(
                source="qualified_ram_q4_bid_ask_quotes",
                quality_level="Q4_EXECUTION",
                expired=False,
                snapshot_at=cutoff.isoformat(),
                source_read_snapshot={
                    "isolation": "REPEATABLE_READ_READ_ONLY",
                    "cutoff": cutoff.isoformat(),
                    "materialized_at": (cutoff + timedelta(microseconds=100)).isoformat(),
                    "mvcc_snapshot": "SYNTHETIC_TEST_ONLY",
                },
            )
            quote = source["quote_records"][0]
            quote.update(
                event_time=event.isoformat(),
                as_of=event.isoformat(),
                available_time=event.isoformat(),
                processed_at=event.isoformat(),
                bid_price="100",
                ask_price="101",
                bid_size="10",
                ask_size="10",
            )
            source["quote_records"] = [quote]
            claim = {
                "account_id": ctl.m["account_id"],
                "decision_scope": ctl.m["scope"],
                "producer_id": "internal-main",
                "generation": ctl.generation,
                "config_version": ctl.next_config["config_version"],
            }
            trace = {"producer_claim": claim, "fixture_status": "ISOLATED_SYNTHETIC"}
            payload = canonical(common)
            c.execute(
                text(
                    """INSERT INTO agent_checkpoint.v3_autonomy_workflow_run(run_id,trigger_origin,trigger_idempotency_key,trigger_payload,trigger_canonical,trigger_sha256,state_references_sha256,created_at,updated_at) VALUES(:id,'SCHEDULE',:key,CAST(:payload AS jsonb),:payload,:hash,:empty,:created,:now)"""
                ),
                {
                    "id": run,
                    "key": "SYNTHETIC:" + str(run),
                    "payload": payload,
                    "hash": digest(common),
                    "empty": digest([]),
                    "created": created,
                    "now": now,
                },
            )
            c.execute(
                text(
                    "INSERT INTO agent_shadow.artifact(run_id,kind,content,content_sha256,recorded_at) VALUES(:id,'SNAPSHOT',CAST(:content AS jsonb),:hash,:now)"
                ),
                {"id": run, "content": json.dumps(source), "hash": digest(source), "now": now},
            )
            c.execute(
                text(
                    "INSERT INTO agent_shadow.expert_trace(run_id,task_key,request_sha256,content,content_sha256,recorded_at) VALUES(:id,'arch007:producer-claim',:hash,CAST(:content AS jsonb),:hash,:now)"
                ),
                {"id": run, "hash": digest(trace), "content": json.dumps(trace), "now": now},
            )
