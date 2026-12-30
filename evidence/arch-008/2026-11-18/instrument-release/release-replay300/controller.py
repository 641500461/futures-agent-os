"""Configured scope orchestration; no actions on import. One stdin session owns its fence.

Production requires complete reviewed manifest; --isolated-rehearsal is restricted
by database name and cannot authorize the pilot database. Errors never show SQL
parameters or token values. Domain operations remain existing project ports.
"""

from __future__ import annotations
from contextlib import contextmanager
from datetime import UTC, datetime
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import time
from uuid import UUID
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor
from futures_agent_os.adapters.grok_service_control import (
    CONTROL_LOCK_KEY,
    LaunchdServiceControl,
    request_stop,
    clear_stop,
)
from futures_agent_os.decision.producer_fence import lock_account, transition
from futures_agent_os.decision import AutonomyModeBinding, AutonomyMode, BindingStatus
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff

HERE = Path(__file__).resolve().parent


def require(value, code):
    if not value:
        raise Gate(code)


class Gate(Exception):
    pass


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def transaction(c):
    with c.begin():
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(text("SET LOCAL lock_timeout='5s'"))
        c.execute(text("SET LOCAL statement_timeout='20s'"))
        yield c


def economics(c):
    result = {}
    for name in ("account", "order", "fill", "ledger", "lot"):
        result[name] = dict(
            c.execute(
                text(
                    f"SELECT count(*) n,md5(coalesce(string_agg(row_to_json(t)::text,E'\\n' ORDER BY row_to_json(t)::text),'')) fingerprint FROM fao.grok_simulation_{name} t"
                )
            )
            .mappings()
            .one()
        )
    return result


class Controller:
    def __init__(self, manifest, *, isolated=False):
        self.m = manifest
        self.root = Path(manifest["repository"])
        self.out = Path(manifest["output_directory"])
        self.isolated = isolated
        self.token = None
        self.baseline = None
        self.stage = "new"
        self.pid = None
        self.before = None
        self.generation = manifest["generation"]
        self.config = read(self.root / ".runtime/maint004/installed.json")
        self.control = LaunchdServiceControl(label=manifest["label"], plist=Path(manifest["plist"]))
        self.port = OperatorPort()
        self.processor = OperatorProcessor()
        self.validate_manifest()
        self.out.mkdir(parents=True, exist_ok=True)
        self.guard = load_module("arch008_new_resume_guard", HERE / "resume_guard.py")
        self.source_guard = load_module("arch008_instrument_pair", HERE / "source_guard.py")
        self.closed_guard = load_module("arch008_instrument_closed", HERE / "closed_session.py")

    def validate_manifest(self):
        m = self.m
        url = make_url(m["db_url"])
        require(url.username == "qiu" and url.query.get("host") == "/tmp", "LOCAL_SOCKET_REQUIRED")
        if self.isolated:
            require(
                url.database.startswith("fao_arch004_shadow_") and m["state"] == "ISOLATED_SYNTHETIC",
                "ISOLATED_DATABASE_REQUIRED",
            )
        else:
            require(
                url.database == "fao_maint003_pilot" and m["state"] == "REVIEWED_READY",
                "REVIEWED_PRODUCTION_MANIFEST_REQUIRED",
            )
            for key in (
                "independent_source_review",
                "independent_complete_release_review",
                "isolated_sql_full_lifecycle_evidence",
            ):
                item = m[key]
                require(isinstance(item, dict) and sha(item["path"]) == item["sha256"], "REVIEW_MISSING")
            require(m["bundle"] == self.config["qualified_run_versions"][0], "ORIGINAL_QUALIFIED_BUNDLE_REQUIRED")
            require(m["label"] == "com.qiu.futures-agent-os.event-quote-pilot", "EXACT_PILOT_REQUIRED")
        require(m["binding_version"] == 5 and m["generation"] == 9, "EXPECTED_BASELINE_VERSION_REQUIRED")
        require(m["active_until"] == "2026-12-10T16:00:00+00:00", "ORIGINAL_CUTOFF_REQUIRED")
        require(
            self.config["real_routing_enabled"] is False and self.config["decision_scope"] == "main-lh-i-simulation",
            "SIMULATION_SCOPE_REQUIRED",
        )
        for f in ("controller.py", "resume_guard.py", "check_candidate.py", "source_guard.py", "closed_session.py"):
            require(sha(HERE / f) == m["helper_hashes"][f], "HELPER_CHANGED")
        require(sha(self.root / ".runtime/maint004/installed.json") == m["old_installed_sha256"], "OLD_CONFIG_CHANGED")
        require(sha(self.control.plist) == m["plist_sha256"], "PLIST_CHANGED")
        p = plistlib.loads(self.control.plist.read_bytes())
        require(p["Label"] == m["label"] and p["ProgramArguments"] == m["program_arguments"], "PROCESS_ARGS_CHANGED")
        for target, item in m["files"].items():
            require(sha(item["source"]) == item["sha256"], "CANDIDATE_FILE_CHANGED")
            actual = self.root / target
            require((sha(actual) if actual.exists() else None) == item["old_sha256"], "PREIMAGE_CHANGED")
        for target, expected in m["unchanged_files"].items():
            require(sha(self.root / target) == expected, "UNCHANGED_RUNTIME_CHANGED")
        for name in ("experts", "full"):
            relative = f".runtime/maint004/{name}.json"
            require(
                read(m["files"][relative]["source"])["profiles"] == read(self.root / relative)["profiles"],
                "ORIGINAL_PROFILES_AND_QUALIFICATIONS_REQUIRED",
            )
        self.next_config = read(m["new_config_source"])
        expected = {**self.config, "binding_version": m["binding_version"] + 1}
        if "research_bars" in self.next_config:
            expected["research_bars"] = self.next_config["research_bars"]
        expected["config_version"] = digest({k: v for k, v in expected.items() if k != "config_version"})
        require(self.next_config == expected, "ONLY_RESEARCH_BARS_AND_TYPED_BINDING_MAY_CHANGE")
        require(digest(self.next_config) == m["new_config_digest"], "CANDIDATE_CONFIG_MISMATCH")

    def emit(self, phase, **facts):
        line = json.dumps({"phase": phase, "at": datetime.now(UTC).isoformat(), **facts}, default=str, sort_keys=True)
        print(line, flush=True)
        with (self.out / "execution.jsonl").open("a") as f:
            f.write(line + "\n")

    def file_identity(self, installed=False):
        require(sha(self.control.plist) == self.m["plist_sha256"], "PLIST_CHANGED")
        for target, item in self.m["files"].items():
            actual = self.root / target
            if (
                installed
                and self.stage in ("activated", "active", "started", "cleared", "resumed")
                and target in (".runtime/maint004/experts.json", ".runtime/maint004/full.json")
            ):
                current, expected = read(actual), read(item["source"])
                current.pop("activation", None)
                expected.pop("activation", None)
                require(current == expected, "ACTIVATED_REGISTRY_PAYLOAD_CHANGED")
            else:
                require(
                    (sha(actual) if actual.exists() else None) == (item["sha256"] if installed else item["old_sha256"]),
                    "INSTALLED_FILE_CHANGED",
                )
        for target, expected in self.m["unchanged_files"].items():
            require(sha(self.root / target) == expected, "UNCHANGED_RUNTIME_CHANGED")
        cfg = read(self.root / ".runtime/maint004/installed.json")
        require(
            cfg
            == (
                self.next_config
                if self.stage in ("authority", "activated", "active", "started", "cleared", "resumed")
                else self.config
            ),
            "INSTALLED_CONFIG_CHANGED",
        )

    def locked(self, c, *, fence=True):
        lock_account(c, UUID(self.m["account_id"]))
        row = dict(
            c.execute(
                text("SELECT * FROM fao.arch_producer_binding WHERE account_id=:id AND decision_scope=:scope"),
                {"id": UUID(self.m["account_id"]), "scope": self.m["scope"]},
            )
            .mappings()
            .one()
        )
        config = self.next_config if self.generation > self.m["generation"] else self.config
        require(
            row["generation"] == self.generation
            and row["config_version"] == config["config_version"]
            and row["producer_id"] == "internal-main"
            and row["state"] == ("PAUSED_NEW_OPEN" if self.generation == self.m["generation"] + 1 else "ACTIVE"),
            "PRODUCER_CHANGED",
        )
        ctl = (
            c.execute(text("SELECT paused,stop_token,request_id FROM fao.grok_operator_control WHERE singleton"))
            .mappings()
            .one()
        )
        if fence:
            require(
                self.token is not None
                and ctl["paused"]
                and ctl["stop_token"] == self.token
                and ctl["request_id"]
                == ("arch007:pause-new-open" if self.generation > self.m["generation"] else self.m["pause_request"]),
                "OWN_FENCE_CHANGED",
            )
        else:
            require(ctl["stop_token"] is None, "UNKNOWN_FENCE_PRESENT")
            expected_request = (
                ("arch007:pause-new-open" if self.generation > self.m["generation"] else self.m["pause_request"])
                if self.stage in ("paused", "cleared")
                else self.m["old_control_request"]
            )
            require(ctl["request_id"] == expected_request, "CONTROL_REQUEST_CHANGED")
        if self.token is not None or self.generation > self.m["generation"]:
            require(
                c.execute(
                    text(
                        "SELECT command='pause' AND status='COMPLETED' FROM fao.grok_operator_command WHERE request_id=:r"
                    ),
                    {"r": self.m["pause_request"]},
                ).scalar_one(),
                "ORIGINAL_PAUSE_COMMAND_CHANGED",
            )
        require(c.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0, "FLAT_REQUIRED")
        require(
            c.execute(
                text("SELECT count(*) FROM fao.grok_simulation_order WHERE status IN ('WORKING','PARTIALLY_FILLED')")
            ).scalar_one()
            == 0,
            "ZERO_WORKING_REQUIRED",
        )
        if self.baseline:
            require(economics(c) == self.baseline, "ECONOMICS_CHANGED")
        return row

    def canonical(self, c, command):
        req = self.m[command + "_request"]
        c.execute(text("LOCK TABLE fao.grok_operator_command IN SHARE ROW EXCLUSIVE MODE"))
        require(
            not c.execute(text("SELECT request_id FROM fao.grok_operator_command WHERE status='PENDING'"))
            .scalars()
            .all(),
            "UNRELATED_PENDING_COMMAND",
        )
        require(
            not c.execute(
                text("SELECT EXISTS(SELECT 1 FROM fao.grok_operator_command WHERE request_id=:r)"), {"r": req}
            ).scalar_one(),
            "REQUEST_ALREADY_USED",
        )
        c.execute(text("SET LOCAL ROLE fao_runtime"))
        self.port.submit(c, command, req, {}, datetime.now(UTC))
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        require(self.processor.process_pending(c, limit=1) == 1, "EXACT_COMMAND_NOT_PROCESSED")
        require(
            c.execute(text("SELECT status FROM fao.grok_operator_command WHERE request_id=:r"), {"r": req}).scalar_one()
            == "COMPLETED",
            "CANONICAL_COMMAND_FAILED",
        )

    def offline(self):
        require(not self.control.status()["loaded"], "TARGET_NOT_UNLOADED")
        require(not self.pid_exists(self.m["expected_old_pid"]), "OLD_PID_PRESENT")

    def pid_exists(self, pid):
        return subprocess.run(["ps", "-p", str(pid), "-o", "pid="], capture_output=True).returncode == 0

    def only_launch(self):
        state = self.control.status()
        require(state["running"] and state["pid"] == self.pid, "NEW_PID_CHANGED")
        result = self.control.runner(["launchctl", "print", self.control.target])
        require(
            result.returncode == 0
            and re.search(r"^\truns = 1$", result.stdout, re.M)
            and re.search(rf"^\tpid = {self.pid}$", result.stdout, re.M),
            "FIRST_LAUNCH_CHANGED",
        )

    def candidate_validate(self):
        if self.isolated:
            return
        paths = {name: self.m["files"][f".runtime/maint004/{name}.json"]["source"] for name in ("experts", "full")}
        env = dict(os.environ)
        env["PYTHONPATH"] = self.m["candidate_source_root"]
        result = subprocess.run(
            [
                str(self.root / ".venv/bin/python"),
                str(HERE / "check_candidate.py"),
                "--experts",
                paths["experts"],
                "--full",
                paths["full"],
                "--policy",
                str(self.root / ".runtime/maint004/execution-policy.json"),
            ],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        (self.out / "candidate-replay.log").write_text(result.stdout + result.stderr)
        require(result.returncode == 0, "NEW_REAL_QUALIFICATION_REPLAY_REQUIRED")

    def replay(self):
        # Subprocess is necessary: installed source has changed since this controller imported domain ports.
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.root / "src")
        if not self.isolated:
            argv = [
                str(self.root / ".venv/bin/python"),
                str(HERE / "check_candidate.py"),
                "--experts",
                str(self.root / ".runtime/maint004/experts.json"),
                "--full",
                str(self.root / ".runtime/maint004/full.json"),
                "--policy",
                str(self.root / ".runtime/maint004/execution-policy.json"),
            ]
        else:
            argv = [
                str(self.root / ".venv/bin/python"),
                "-c",
                """from pathlib import Path
import json
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile,invoke
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile,invoke as full
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
for name,typ,fn in [('experts',ExpertProfile,invoke),('full',FullPhaseProfile,full)]:
 for entry in json.load(open('.runtime/maint004/'+name+'.json'))['profiles'].values():
  q=entry['qualification']; result=fn(typ(**entry['config']),q['input'],lambda request:q['provider_receipt'])
  assert result['status']=='COMPLETED' and result['output']==q['output']
print(runtime_versions(Path('.runtime/maint004/experts.json'),Path('.runtime/maint004/full.json'),Path('.runtime/maint004/execution-policy.json')))
""",
            ]
        result = subprocess.run(argv, cwd=self.root, env=env, capture_output=True, text=True, timeout=300)
        (self.out / "installed-replay.log").write_text(result.stdout + result.stderr)
        require(result.returncode == 0, "INSTALLED_PASSIVE_REPLAY_FAILED")

    def install(self):
        backup = self.out / "product-before"
        backup.mkdir()
        staged = []
        for target, item in self.m["files"].items():
            dest = self.root / target
            if dest.exists():
                old = backup / target
                old.parent.mkdir(parents=True, exist_ok=True)
                old.write_bytes(dest.read_bytes())
            dest.parent.mkdir(parents=True, exist_ok=True)
            temp = dest.with_name(dest.name + ".strategy-install-tmp")
            with temp.open("xb") as f:
                f.write(Path(item["source"]).read_bytes())
            require(sha(temp) == item["sha256"], "COPY_HASH_FAILED")
            staged.append((temp, dest))
        for temp, dest in staged:
            os.replace(temp, dest)

    def migrate(self):
        """Only explicit reviewed DB targets; schema-only transaction, unchanged economy/control."""
        for target in self.m["migration_targets"]:
            url = make_url(target["db_url"])
            require(url.username == "qiu" and url.query.get("host") == "/tmp", "LOCAL_MIGRATION_REQUIRED")
            require(
                (
                    url.database.startswith("fao_arch004_shadow_")
                    if self.isolated
                    else url.database in ("fao_maint003_pilot", "fao_grok_simulation")
                ),
                "UNREVIEWED_MIGRATION_DATABASE",
            )
            engine = create_engine(target["db_url"], hide_parameters=True)

            def observe():
                with engine.connect() as connection, connection.begin():
                    connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                    return {
                        "schema": connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one(),
                        "economics": economics(connection),
                        "control": dict(
                            connection.execute(
                                text(
                                    "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"
                                )
                            )
                            .mappings()
                            .one()
                        ),
                    }

            before = observe()
            require(before["schema"] in target["allowed_from"], "SCHEMA_BASELINE_CHANGED")
            env = dict(os.environ, FAO_DATABASE_URL=target["db_url"], PYTHONPATH=str(self.root / "src"))
            log = self.out / ("migration-" + url.database + ".log")
            with log.open("x") as output:
                result = subprocess.run(
                    [str(self.root / ".venv/bin/alembic"), "upgrade", self.m["migration_revision"]],
                    cwd=self.root,
                    env=env,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    timeout=120,
                )
            require(result.returncode == 0, "MIGRATION_FAILED")
            after = observe()
            require(after["schema"] == self.m["migration_revision"], "SCHEMA_TARGET_MISSING")
            require(
                after["economics"] == before["economics"] and after["control"] == before["control"],
                "MIGRATION_BUSINESS_FACTS_CHANGED",
            )
            (self.out / ("migration-" + url.database + ".json")).write_text(
                json.dumps({"before": before, "after": after, "schema_only": True}, default=str, indent=2) + "\n"
            )
            engine.dispose()

    def authority(self, c):
        old = (
            c.execute(
                text(
                    "SELECT * FROM fao.autonomy_mode_binding WHERE binding_id=:id ORDER BY version DESC LIMIT 1 FOR UPDATE"
                ),
                {"id": UUID(self.config["binding_id"])},
            )
            .mappings()
            .one()
        )
        require(
            old["version"] == self.m["binding_version"]
            and old["run_versions_sha256"] == self.config["qualified_run_versions"][0],
            "BINDING_CHANGED",
        )
        authority_cutoff(
            c,
            self.config,
            datetime.fromisoformat(self.m["active_until"]),
            datetime.now(UTC),
            old["run_versions_sha256"],
        )
        now = RecordedAt.from_datetime(datetime.now(UTC))
        typed = AutonomyModeBinding(
            EntityId("mode_binding", old["binding_id"]),
            self.m["binding_version"] + 1,
            AutonomyMode(old["mode"]),
            BindingStatus(old["binding_status"]),
            EntityId("simulation_account", old["account_id"]),
            EntityId("mandate", old["mandate_id"]),
            old["mandate_version"],
            self.m["bundle"],
            RecordedAt.from_datetime(old["expires_at"]),
            now,
            old["scope_sha256"],
            old["scan_policy_ref"],
            old["universe_policy_ref"],
            self.m["qualified_ref"],
            "USER_AUTHORIZED_CONFIGURED_INSTRUMENTS_AND_MINUTE_BAR_RESEARCH",
            "user:operator",
            self.m["evidence_ref"],
        )
        params = dict(old)
        params.update(
            version=self.m["binding_version"] + 1,
            run_versions_sha256=self.m["bundle"],
            binding_sha256=typed.binding_hash,
            recorded_at=now.value,
            qualified_artifact_ref=typed.qualified_artifact_ref,
            transition_reason=typed.transition_reason,
            transition_actor=typed.transition_actor,
            evidence_ref=typed.evidence_ref,
            scope_snapshot=json.dumps(old["scope_snapshot"]),
        )
        names = list(params)
        c.execute(
            text(
                "INSERT INTO fao.autonomy_mode_binding("
                + ",".join(names)
                + ") VALUES("
                + ",".join("CAST(:scope_snapshot AS jsonb)" if n == "scope_snapshot" else ":" + n for n in names)
                + ")"
            ),
            params,
        )
        transition(
            c,
            account_id=UUID(self.m["account_id"]),
            decision_scope=self.m["scope"],
            strategies=(self.config["strategy_ref"],),
            expected_generation=self.m["generation"],
            producer_id="internal-main",
            config_version=self.next_config["config_version"],
            state="PAUSED_NEW_OPEN",
            evidence_ref=self.m["evidence_ref"],
        )

    def activate(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.root / "src")
        program = r"""import json,sys
from pathlib import Path
from datetime import datetime,UTC
from futures_agent_os.agent_orchestration.scoped_activation import continuous_activation
from futures_agent_os.agent_orchestration.arch_shadow import digest
m=json.load(open(sys.argv[1]));root=Path(m['repository']);cfg=json.load(open(root/'.runtime/maint004/installed.json'))
for kind,name,mode in [('expert','experts','SHADOW'),('full_phase','full','SIMULATION_PROPOSAL_ONLY')]:
 path=root/'.runtime/maint004'/f'{name}.json';reg=json.load(open(path))
 until,authority=continuous_activation(active_until=m['active_until'],installed_runtime=root/'.runtime/maint004/installed.json',database_url=m['db_url'],registry=reg,kind=kind,account_id=cfg['account_id'],decision_scope=m['scope'],strategy_ref=cfg['strategy_ref'],now=datetime.now(UTC))
 reg['activation']={'mode':mode,'account_id':cfg['account_id'],'decision_scope':m['scope'],'strategy_ref':cfg['strategy_ref'],'active_from':datetime.now(UTC).isoformat(),'active_until':until.isoformat(),'profiles_sha256':digest({k:v['qualification']['profile_sha256'] for k,v in reg['profiles'].items()}),'installed_authority':authority}
 path.write_text(json.dumps(reg,indent=2)+'\n')
"""
        path = self.out / "activation-input.json"
        path.write_text(json.dumps(self.m, indent=2) + "\n")
        result = subprocess.run(
            [str(self.root / ".venv/bin/python"), "-c", program, str(path)],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        (self.out / "activation.log").write_text(result.stdout + result.stderr)
        require(result.returncode == 0, "CONTINUOUS_ACTIVATION_FAILED")

    def activation_identity(self):
        for name, mode in [("experts", "SHADOW"), ("full", "SIMULATION_PROPOSAL_ONLY")]:
            reg = read(self.root / ".runtime/maint004" / f"{name}.json")
            a = reg["activation"]
            authority = a["installed_authority"]
            require(
                a["mode"] == mode
                and a["account_id"] == self.config["account_id"]
                and a["decision_scope"] == self.m["scope"]
                and a["strategy_ref"] == self.config["strategy_ref"]
                and datetime.fromisoformat(a["active_until"]) == datetime.fromisoformat(self.m["active_until"])
                and a["profiles_sha256"]
                == digest({k: v["qualification"]["profile_sha256"] for k, v in reg["profiles"].items()})
                and authority["config_version"] == self.next_config["config_version"]
                and authority["binding_version"] == self.m["binding_version"] + 1
                and authority["run_versions_sha256"] == self.m["bundle"],
                "ACTIVATION_IDENTITY_CHANGED",
            )

    def started_offset(self):
        log = self.root / ".runtime/maint004/service.log"
        with log.open("rb") as f:
            st = os.fstat(f.fileno())
            require(
                (st.st_dev, st.st_ino) == (self.before.st_dev, self.before.st_ino)
                and st.st_size >= self.before.st_size,
                "LOG_CHANGED",
            )
            f.seek(self.before.st_size)
            while True:
                offset = f.tell()
                line = f.readline()
                if not line.endswith(b"\n"):
                    return None
                try:
                    record = json.loads(line)
                except ValueError, UnicodeError:
                    continue
                if isinstance(record, dict) and record.get("main_runtime") == "STARTED":
                    require(
                        record.get("scope") == self.m["scope"]
                        and record.get("instruments") == self.next_config["instruments"],
                        "WRONG_STARTED_IDENTITY",
                    )
                    return offset

    def configured_guard(self):
        guard = self.guard
        m = {
            **self.m["resume"],
            "repository": str(self.root),
            "db_url": self.m["db_url"],
            "database_name": make_url(self.m["db_url"]).database,
            "account_id": self.m["account_id"],
            "scope": self.m["scope"],
            "pid": self.pid,
            "generation": self.generation,
            "binding_version": self.m["binding_version"] + 1,
            "config_version": self.next_config["config_version"],
            "bundle": self.m["bundle"],
            "binding_id": self.config["binding_id"],
            "pause_request": "arch007:pause-new-open",
            "resume_request": self.m["resume_request"],
            "process_started_after": self.started_time.isoformat(),
            "control_restore_only": bool(self.m.get("closed_control")),
            "instruments": self.next_config["instruments"],
        }
        guard.configure(m)
        return guard

    def closed_proof(self, c, now):
        item = self.m["closed_control"]
        require(sha(item["path"]) == item["sha256"], "DATED_ATTESTATION_CHANGED")
        proof = self.closed_guard.closed_session_proof(
            read(item["path"]), now, expected_date=item["expected_date"], instruments=self.next_config["instruments"]
        )
        c.execute(text("SET LOCAL ROLE fao_agent_worker"))
        for commitment in proof["source_metadata"]:
            row = (
                c.execute(
                    text("""SELECT a.content->>'calendar_source_ref' source_ref,a.content->>'instrument' instrument,a.content->>'trading_date' trading_date,r.trigger_origin,pc.content->'producer_claim' claim
                FROM agent_shadow.artifact a JOIN agent_checkpoint.v3_autonomy_workflow_run r ON r.run_id=a.run_id
                JOIN agent_shadow.expert_trace pc ON pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim'
                WHERE a.run_id=:rid AND a.kind='SNAPSHOT' AND a.content_sha256=:sha"""),
                    {"rid": commitment["run_id"], "sha": commitment["artifact_sha256"]},
                )
                .mappings()
                .one()
            )
            require(
                row["source_ref"] == commitment["product_source_ref"]
                and row["instrument"] == commitment["instrument"]
                and row["trading_date"] == item["expected_date"]
                and row["trigger_origin"] in ("MARKET", "SCHEDULE")
                and row["claim"]
                == {
                    "account_id": self.m["account_id"],
                    "decision_scope": self.m["scope"],
                    "producer_id": "internal-main",
                    "generation": self.m["generation"],
                    "config_version": self.config["config_version"],
                },
                "DATED_PRODUCT_COMMITMENT_MISMATCH",
            )
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        service = dict(
            c.execute(text("SELECT status,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"))
            .mappings()
            .one()
        )
        reasons = (
            c.execute(text("SELECT reason FROM fao.grok_simulation_outage WHERE ended_at IS NULL")).scalars().all()
        )
        require(
            service["status"] in ("RUNNING", "RECOVERING")
            and (service["last_quote_at"] is None or service["last_quote_at"] <= proof["last_day_phase_ended"])
            and all(reason == "SERVICE_RESTART_GAP" for reason in reasons),
            "UNEXPLAINED_SERVICE_STATE",
        )
        return {**proof, "service": service, "open_outage_reasons": reasons}

    def current_sources(self, c):
        if self.isolated:
            return self.guard.source_read(c, True)
        from futures_agent_os.adapters.pilot_current_q4 import fetch_pair, CurrentQ4Unavailable

        try:
            if self.m.get("closed_control"):
                return {
                    "health": fetch_pair(self.root / ".runtime/maint004", self.pid, health_only=True),
                    "closed": self.closed_proof(c, self.guard.database_now(c)),
                }
            return fetch_pair(self.root / ".runtime/maint004", self.pid)
        except (FileNotFoundError, ConnectionRefusedError, TimeoutError) as exc:
            raise self.guard.ResumeGuardError("SOURCE_PAIR_UNAVAILABLE") from exc
        except CurrentQ4Unavailable as exc:
            if str(exc) == "SOURCE_PAIR_UNAVAILABLE":
                raise self.guard.ResumeGuardError(str(exc)) from exc
            raise

    def validate_sources(self, rows, now):
        if self.m.get("closed_control"):
            health = rows["health"]
            require(
                health["kind"] == "MAINTENANCE_MAIN_STATUS"
                and health["pid"] == self.pid
                and health["account_id"] == self.next_config["account_id"]
                and health["scope"] == self.m["scope"]
                and health["config_version"] == self.next_config["config_version"],
                "WRONG_HEALTH_IDENTITY",
            )
            schedulers = health["schedulers"]
            require(
                set(schedulers) == set(self.next_config["instruments"])
                and all(
                    item["thread_alive"] is True and item["error_present"] is False for item in schedulers.values()
                ),
                "MAIN_SCHEDULER_UNHEALTHY",
            )
            item = self.m["closed_control"]
            proof = self.closed_guard.closed_session_proof(
                read(item["path"]),
                now,
                expected_date=item["expected_date"],
                instruments=self.next_config["instruments"],
            )
            return {
                "kind": "CLOSED_SESSION_CONTROL_RESUME",
                "execution_readiness": "NOT_CERTIFIED",
                "certified_instruments": [],
                "interval_end": proof["night_auction_boundary"],
            }
        if self.isolated:
            return self.guard.validate_pair(rows, now)
        try:
            phase_start = self.source_guard.stamp(self.m["resume"]["phase_start"])
            phase_end = self.source_guard.stamp(self.m["resume"]["phase_end"])
            require(phase_start <= now < phase_end, "FROZEN_OPEN_WINDOW_REQUIRED")
            require(
                all(
                    self.source_guard.stamp(row["phase_start"]) == phase_start
                    and self.source_guard.stamp(row["phase_end"]) == phase_end
                    for row in rows["sources"]
                ),
                "FROZEN_SOURCE_PHASE_REQUIRED",
            )
            require(
                rows["pid"] == self.pid and rows["config_version"] == self.next_config["config_version"],
                "WRONG_HEALTH_IDENTITY",
            )
            schedulers = rows["schedulers"]
            require(
                set(schedulers) == set(self.config["instruments"])
                and all(
                    item["thread_alive"] is True and item["error_present"] is False for item in schedulers.values()
                ),
                "MAIN_SCHEDULER_UNHEALTHY",
            )
            return self.source_guard.validate_pair(
                rows,
                pid=self.pid,
                account_id=self.m["account_id"],
                scope=self.m["scope"],
                config_version=self.next_config["config_version"],
                process_started=self.started_time,
                now=now,
                lh_rule_sha256=self.m["lh_rule_sha256"],
            )
        except ValueError as exc:
            raise self.guard.ResumeGuardError(str(exc)) from exc

    def check_sources(self, c):
        guard = self.configured_guard()
        proof = {"mode": "READONLY_READINESS_CHECK", "eligible": False, "sources": []}
        try:
            with c.begin():
                c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                c.execute(text("SET LOCAL ROLE fao_business_owner"))
                c.execute(text("SET LOCAL statement_timeout='10s'"))
                settings = c.execute(
                    text("SELECT current_setting('transaction_read_only'),current_setting('transaction_isolation')")
                ).one()
                require(settings == ("on", "repeatable read"), "READONLY_RR_REQUIRED")
                proof["settings"] = {"read_only": settings[0], "isolation": settings[1]}
                now = guard.database_now(c)
                proof["identity"] = guard.identity(c, now)
                proof["sources"] = self.current_sources(c)
                proof["summary"] = self.validate_sources(proof["sources"], guard.database_now(c))
                self.only_launch()
                final_now = guard.database_now(c)
                guard.service_readiness(c, final_now)
                self.validate_sources(proof["sources"], final_now)
                proof["eligible"] = True
        except guard.ResumeGuardError as exc:
            if str(exc) not in self.readiness_codes:
                raise
            proof["blocker"] = str(exc)
        path = self.out / ("source-check-" + datetime.now(UTC).strftime("%H%M%S%f") + ".json")
        path.write_text(json.dumps(proof, default=str, indent=2) + "\n")
        self.emit(
            "check-sources",
            eligible=proof["eligible"],
            proof=str(path),
            blocker=proof.get("blocker"),
            paused=True,
            fenced=False,
        )

    readiness_codes = {
        "BOTH_EXACT_SOURCES_REQUIRED",
        "STALE_OR_FUTURE_SOURCE_TIME",
        "OLD_PROCESS_OR_FUTURE_RUN",
        "SOURCE_PHASE_NOT_ACTIVE",
        "SOURCE_NOT_CURRENT_QUALIFIED_RAM_Q4",
        "CURRENT_SERVICE_NOT_READY",
        "ALL_CURRENT_ACTIVE_SOURCES_REQUIRED",
        "STALE_OR_INVALID_LINEAGE",
        "ACTUAL_CURRENT_PHASE_REQUIRED",
        "NO_OBSERVATION_SESSION",
        "SOURCE_PAIR_UNAVAILABLE",
    }

    def resume(self, c):
        guard = self.configured_guard()
        attempt = {
            "mode": "CANONICAL_RESUME_ATTEMPT",
            "identity": None,
            "sources": [],
            "pre_write_eligible": False,
            "post_write_eligible": False,
            "transaction_commit": "NOT_YET_OBSERVED_IN_THIS_PROOF",
        }
        path = self.out / ("resume-attempt-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + ".json")
        try:
            now = guard.database_now(c)
            attempt["observed_at"] = now
            identity = guard.identity(c, now)
            attempt["identity"] = identity
            rows = self.current_sources(c)
            attempt["sources"] = rows
            attempt["summary"] = self.validate_sources(rows, guard.database_now(c))
            self.only_launch()
            guard.service_readiness(c, guard.database_now(c))
            self.validate_sources(rows, guard.database_now(c))
            attempt["pre_write_eligible"] = True
            before_path = path.with_name(path.stem + "-before-write.json")
            with before_path.open("x") as output:
                output.write(json.dumps(attempt, default=str, indent=2) + "\n")
            attempt["pre_write_proof"] = str(before_path)
            guard.consume_exact_resume(c, identity["control"])
            require(
                c.execute(
                    text(
                        "SELECT NOT paused AND stop_token IS NULL AND request_id=:r FROM fao.grok_operator_control WHERE singleton"
                    ),
                    {"r": self.m["resume_request"]},
                ).scalar_one(),
                "CANONICAL_CONTROL_READBACK_FAILED",
            )
            final_now = guard.database_now(c)
            guard.service_readiness(c, final_now)
            if self.m.get("closed_control"):
                rows = self.current_sources(c)
                attempt["postwrite_sources"] = rows
            self.validate_sources(rows, guard.database_now(c))
            attempt["post_write_eligible"] = True
        except Exception as exc:
            attempt["blocker"] = (
                str(exc)
                if isinstance(exc, guard.ResumeGuardError)
                else (exc.args[0] if type(exc) is Gate else type(exc).__name__)
            )
            attempt["transaction_commit"] = "WILL_ROLL_BACK_BY_CALLER"
            raise
        finally:
            with path.open("x") as output:
                output.write(json.dumps(attempt, default=str, indent=2) + "\n")
            self.emit(
                "resume-attempt-proof",
                proof=str(path),
                pre_write_eligible=attempt["pre_write_eligible"],
                post_write_eligible=attempt["post_write_eligible"],
            )

    def run(self, c, commands):
        phases = [
            "preflight",
            "pause",
            "stop",
            "install",
            "verify-installed",
            "migrate",
            "authority",
            "activate",
            "active",
            "start",
            "clear-stop",
            "resume",
        ]
        for raw in commands:
            action = raw.strip()
            if action == "exit":
                return
            if action == "check-sources":
                require(self.stage == "cleared" and phases == ["resume"], "READINESS_CHECK_REQUIRES_CLEARED_STAGE")
                self.file_identity(True)
                self.check_sources(c)
                continue
            require(phases and action == phases[0], "WRONG_PHASE")
            self.file_identity(self.stage not in ("new", "preflight", "paused", "stopped"))
            if action == "preflight":
                self.candidate_validate()
            if action == "verify-installed":
                self.offline()
                self.replay()
                env = dict(os.environ)
                env["PYTHONPATH"] = str(self.root / "src")
                result = subprocess.run(
                    [str(self.root / ".venv/bin/python"), "-m", "pytest", *self.m["installed_tests"]],
                    cwd=self.root,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
                (self.out / "installed-tests.log").write_text(result.stdout + result.stderr)
                require(result.returncode == 0, "INSTALLED_TESTS_FAILED")
                for index, argv in enumerate(self.m.get("post_install_commands", [])):
                    require(
                        "--serve" not in argv and "--run-once" not in argv and "--qualify-synthetic" not in argv,
                        "PASSIVE_CHECK_ONLY",
                    )
                    passive = subprocess.run(argv, cwd=self.root, env=env, capture_output=True, text=True, timeout=120)
                    (self.out / f"post-install-passive-{index}.log").write_text(passive.stdout + passive.stderr)
                    require(passive.returncode == 0, "SCOPED_PASSIVE_COMPATIBILITY_FAILED")
            elif action == "activate":
                self.offline()
                self.activate()
            elif action == "resume":
                try:
                    with transaction(c):
                        self.locked(c, fence=False)
                        self.resume(c)
                except self.guard.ResumeGuardError as exc:
                    if str(exc) not in self.readiness_codes:
                        raise
                    self.emit(
                        "resume-readiness-refused", blocker=str(exc), paused=True, fenced=False, phase_advanced=False
                    )
                    continue
            else:
                with transaction(c):
                    if action == "preflight":
                        require(self.control.status()["pid"] == self.m["expected_old_pid"], "OLD_PID_CHANGED")
                        self.locked(c, fence=False)
                        self.baseline = economics(c)
                    elif action == "pause":
                        self.locked(c, fence=False)
                        self.canonical(c, "pause")
                        require(self.port.service_guard(c, "stop")["allowed"], "STOP_GUARD_REJECTED")
                    elif action == "stop":
                        self.locked(c, fence=False)
                        guard, self.token = request_stop(c)
                        require(self.token is not None and guard["allowed"], "FENCE_REJECTED")
                    else:
                        self.locked(c)
                        if action == "install":
                            self.offline()
                            self.install()
                        elif action == "migrate":
                            self.offline()
                            self.migrate()
                        elif action == "authority":
                            self.offline()
                            self.authority(c)
                        elif action == "active":
                            self.offline()
                            self.activation_identity()
                            authority_cutoff(
                                c,
                                self.next_config,
                                datetime.fromisoformat(self.m["active_until"]),
                                datetime.now(UTC),
                                self.m["bundle"],
                            )
                            transition(
                                c,
                                account_id=UUID(self.m["account_id"]),
                                decision_scope=self.m["scope"],
                                strategies=(self.config["strategy_ref"],),
                                expected_generation=self.m["generation"] + 1,
                                producer_id="internal-main",
                                config_version=self.next_config["config_version"],
                                state="ACTIVE",
                                evidence_ref=self.m["evidence_ref"],
                            )
                        elif action == "start":
                            self.offline()
                            require(self.port.service_guard(c, "start")["allowed"], "START_GUARD_REJECTED")
                            self.before = (self.root / ".runtime/maint004/service.log").stat()
                            self.started_time = datetime.now(UTC)
                            self.control.start()
                        elif action == "clear-stop":
                            self.only_launch()
                            offset = self.started_offset()
                            if offset is None:
                                self.emit("awaiting-started", paused=True, fenced=True)
                                continue
                            clear_stop(c, self.token)
                            require(
                                c.execute(
                                    text(
                                        "SELECT paused AND stop_token IS NULL FROM fao.grok_operator_control WHERE singleton"
                                    )
                                ).scalar_one(),
                                "CLEAR_FAILED",
                            )
                            self.only_launch()
                if action == "stop":
                    self.emit("fence-committed", paused=True, fenced=True)
                    with transaction(c):
                        self.locked(c)
                        self.control.stop()
                        deadline = time.monotonic() + 30
                        while time.monotonic() < deadline:
                            if not self.control.status()["loaded"] and not self.pid_exists(self.m["expected_old_pid"]):
                                break
                            time.sleep(0.1)
                        self.offline()
                if action == "authority":
                    self.generation = self.m["generation"] + 1
                    # Deliberately after SQL commit. If persistence fails: leave fence and stop; inspect.
                    (self.root / ".runtime/maint004/installed.json").write_text(
                        json.dumps(self.next_config, indent=2) + "\n"
                    )
                if action == "active":
                    self.generation = self.m["generation"] + 2
                if action == "start":
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        state = self.control.status()
                        if state["running"] and state["pid"]:
                            self.pid = state["pid"]
                            break
                        time.sleep(0.1)
                    require(self.pid and self.pid != self.m["expected_old_pid"], "NEW_PID_ABSENT")
                    self.only_launch()
                if action == "clear-stop":
                    self.token = None
            phases.pop(0)
            self.stage = {
                "preflight": "preflight",
                "pause": "paused",
                "stop": "stopped",
                "install": "installed",
                "verify-installed": "verified",
                "migrate": "migrated",
                "authority": "authority",
                "activate": "activated",
                "active": "active",
                "start": "started",
                "clear-stop": "cleared",
                "resume": "resumed",
            }[action]
            self.emit(
                action,
                generation=self.generation,
                pid=self.pid,
                paused=action != "resume",
                fenced=self.token is not None,
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--execute-reviewed-phases", action="store_true", required=True)
    parser.add_argument("--isolated-rehearsal", action="store_true")
    args = parser.parse_args()
    ctl = Controller(read(args.manifest), isolated=args.isolated_rehearsal)
    require(Path.cwd() == ctl.root, "WRONG_CWD")
    with create_engine(ctl.m["db_url"], hide_parameters=True).connect() as c:
        require(
            c.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": CONTROL_LOCK_KEY}).scalar_one(),
            "OTHER_CONTROLLER_ACTIVE",
        )
        c.commit()
        try:
            ctl.run(c, sys.stdin)
        finally:
            c.rollback()
            c.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": CONTROL_LOCK_KEY})
            c.commit()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "REFUSED_STOP_AND_INSPECT_PAUSE_FENCE",
                    "code": exc.args[0] if type(exc) is Gate else type(exc).__name__,
                }
            ),
            flush=True,
        )
        raise SystemExit(1)
