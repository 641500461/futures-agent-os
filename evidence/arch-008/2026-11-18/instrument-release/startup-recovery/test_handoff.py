"""Real isolated lock/token handoff; no launchd or provider calls."""

from datetime import datetime, UTC, timedelta
import hashlib
import importlib.util
import json
from pathlib import Path
from uuid import UUID
import pytest
from sqlalchemy import create_engine, text
from futures_agent_os.shared_kernel import RecordedAt

HERE = Path(__file__).resolve().parent
BASE = HERE.parent / "release"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = load("startup_recovery_test", HERE / "controller.py")
fixture = load("startup_recovery_fixture", BASE / "sql_fixture.py")
URL = "postgresql+psycopg://qiu@/fao_arch004_shadow_startup_recovery_20261118?host=/tmp"


@pytest.fixture
def state(tmp_path, monkeypatch):
    engine = create_engine(URL, hide_parameters=True)
    fixture.reset(engine)
    config = json.loads((BASE / "baseline-installed.json").read_text())
    fixture.seed_authority(engine, config, config["qualified_run_versions"][0])
    ctl = object.__new__(mod.Recovery)
    ctl.config = config
    ctl.next_config = {**config, "binding_version": 6}
    ctl.next_config["config_version"] = mod.base.digest(
        {k: v for k, v in ctl.next_config.items() if k != "config_version"}
    )
    ctl.m = {
        "db_url": URL,
        "account_id": config["account_id"].removeprefix("simulation_account_"),
        "scope": config["decision_scope"],
        "pause_request": "recovery-fixture-pause",
        "resume_request": "recovery-fixture-resume",
        "generation": 9,
        "binding_version": 5,
        "bundle": config["qualified_run_versions"][0],
        "active_until": "2026-12-10T16:00:00+00:00",
        "qualified_ref": "fixture:existing",
        "evidence_ref": "fixture:recovery",
    }
    ctl.port = mod.base.OperatorPort()
    ctl.processor = mod.base.OperatorProcessor()
    ctl.root = tmp_path
    ctl.out = tmp_path
    ctl.stage = "active"
    ctl.generation = 11
    ctl.recovery_stage = "new"
    ctl.token = None
    ctl.pid = None
    (tmp_path / ".runtime/maint004").mkdir(parents=True)
    (tmp_path / ".runtime/maint004/installed.json").write_text(json.dumps(ctl.next_config))
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        mod.base.Controller.canonical(ctl, c, "pause")
        _, token = mod.base.request_stop(c)
        mod.base.Controller.authority(ctl, c)
        mod.base.transition(
            c,
            account_id=UUID(ctl.m["account_id"]),
            decision_scope=ctl.m["scope"],
            strategies=(config["strategy_ref"],),
            expected_generation=10,
            producer_id="internal-main",
            config_version=ctl.next_config["config_version"],
            state="ACTIVE",
            evidence_ref="fixture:recovery",
        )
    with engine.connect() as owner:
        assert owner.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": mod.base.CONTROL_LOCK_KEY}).scalar_one()
        owner.commit()
        original_backend = owner.execute(text("SELECT pg_backend_pid()")).scalar_one()
        owner.commit()
        with engine.begin() as c:
            control = (
                c.execute(
                    text("SELECT paused,request_id,stop_requested_at FROM fao.grok_operator_control WHERE singleton")
                )
                .mappings()
                .one()
            )
            pause = dict(
                c.execute(
                    text(
                        "SELECT request_id,command,status,payload,content_sha256,processed_at FROM fao.grok_operator_command WHERE request_id=:r"
                    ),
                    {"r": ctl.m["pause_request"]},
                )
                .mappings()
                .one()
            )
            producer = dict(
                c.execute(
                    text(
                        "SELECT account_id::text,decision_scope,producer_id,generation,state,config_version FROM fao.arch_producer_binding"
                    )
                )
                .mappings()
                .one()
            )
            mode = dict(
                c.execute(
                    text(
                        "SELECT binding_id::text,version,run_versions_sha256 FROM fao.autonomy_mode_binding ORDER BY version DESC LIMIT 1"
                    )
                )
                .mappings()
                .one()
            )
            economics = mod.base.economics(c)
        ctl.attest = {
            "db_url": URL,
            "original_controller_os_pid": 98765,
            "original_controller_backend_pid": original_backend,
            "control": {**dict(control), "fence_sha256": hashlib.sha256(str(token).encode()).hexdigest()},
            "original_pause": pause,
            "producer": producer,
            "mode": mode,
            "economics": economics,
            "installed_config_sha256": mod.base.digest(ctl.next_config),
            "fence_committed_at": control["stop_requested_at"] + timedelta(microseconds=1),
            "observed_at": datetime.now(UTC),
        }
        ctl.baseline = economics
        ctl.r = {"failed_pids": [45678]}
        monkeypatch.setattr(ctl, "offline", lambda: None)
        monkeypatch.setattr(ctl, "pid_exists", lambda pid: False)
        monkeypatch.setattr(ctl, "images", lambda patched: None)
        yield engine, owner, ctl, token
    engine.dispose()


def test_known_fence_requires_original_lock_exit_and_exact_hash(state):
    engine, owner, ctl, token = state
    with engine.connect() as next_c:
        assert not next_c.execute(
            text("SELECT pg_try_advisory_lock(:k)"), {"k": mod.base.CONTROL_LOCK_KEY}
        ).scalar_one()
        next_c.rollback()
        owner.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": mod.base.CONTROL_LOCK_KEY})
        owner.commit()
        assert next_c.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": mod.base.CONTROL_LOCK_KEY}).scalar_one()
        next_c.commit()
        original = ctl.attest["control"]["fence_sha256"]
        ctl.attest["control"]["fence_sha256"] = "0" * 64
        with pytest.raises(mod.base.Gate, match="KNOWN_OWN_FENCE_CHANGED"):
            with mod.base.transaction(next_c):
                ctl.accept_known_fence(next_c)
        assert ctl.token is None
        ctl.attest["control"]["fence_sha256"] = original
        with mod.base.transaction(next_c):
            ctl.accept_known_fence(next_c)
        assert ctl.token == token and ctl.recovery_stage == "owned"
        with mod.base.transaction(next_c):
            ctl.facts(next_c)
            mod.base.clear_stop(next_c, ctl.token)
            ctl.facts(next_c, cleared=True)
        next_c.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": mod.base.CONTROL_LOCK_KEY})
        next_c.commit()


def test_postwrite_failure_rolls_back_owned_clear_and_original_pause_mutation_refuses(state):
    engine, owner, ctl, token = state
    with engine.connect() as c:
        ctl.token = token
        with pytest.raises(RuntimeError, match="POSTWRITE"):
            with mod.base.transaction(c):
                ctl.facts(c)
                mod.base.clear_stop(c, token)
                ctl.facts(c, cleared=True)
                raise RuntimeError("POSTWRITE")
        with mod.base.transaction(c):
            assert ctl.facts(c) == token
        ctl.attest["original_pause"]["content_sha256"] = "0" * 64
        with pytest.raises(mod.base.Gate, match="ORIGINAL_CANONICAL_PAUSE_CHANGED"):
            with mod.base.transaction(c):
                ctl.facts(c)
