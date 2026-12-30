"""Actual disposable PostgreSQL role regression; never targets a service label."""

from datetime import UTC, datetime
import importlib.util
import os
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor
from futures_agent_os.adapters.grok_service_control import clear_stop, request_stop
from futures_agent_os.decision.producer_fence import lock_account
from futures_agent_os.shared_kernel import EntityId, RecordedAt

HERE = Path(__file__).resolve().parent
URL = os.environ.get("ARCH008_DEPLOYMENT_TEST_DB_URL", "")
parsed = make_url(URL) if URL else None
assert parsed and parsed.database.startswith("fao_arch004_shadow_"), "DISPOSABLE_DATABASE_REQUIRED"
assert parsed.username == "qiu" and parsed.query.get("host") == "/tmp", "EXPECTED_LOCAL_TEST_OWNER_REQUIRED"
spec = importlib.util.spec_from_file_location("arch008_deployment_helper", HERE.parent / "controlled_install.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
ACCOUNT = EntityId.deterministic("simulation_account", "arch008-deployment-permission-test")


@pytest.fixture
def db(monkeypatch):
    engine = create_engine(URL)
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        for table in ("outbox", "task", "command", "control"):
            c.execute(text(f"DELETE FROM fao.grok_operator_{table}"))
        PersistentSimulation().initialize(c, ACCOUNT, RecordedAt.from_datetime(datetime.now(UTC)))
        c.execute(
            text(
                "INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id) VALUES(TRUE,FALSE,clock_timestamp(),'fixture-initial-control')"
            )
        )
    monkeypatch.setattr(helper, "emit", lambda *args, **kwargs: None)
    monkeypatch.setattr(helper.CONTROL.__class__, "stop", lambda self: pytest.fail("NO_SERVICE_ACTION_IN_SQL_TEST"))
    monkeypatch.setattr(helper.CONTROL.__class__, "start", lambda self: pytest.fail("NO_SERVICE_ACTION_IN_SQL_TEST"))
    yield engine
    engine.dispose()


def state(db):
    with db.connect() as c:
        return {
            "paused": c.execute(text("SELECT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one(),
            "is_fenced": c.execute(
                text("SELECT stop_token IS NOT NULL FROM fao.grok_operator_control WHERE singleton")
            ).scalar_one(),
            **{
                name: c.execute(text(f"SELECT count(*) FROM fao.grok_operator_{name}")).scalar_one()
                for name in ("command", "task", "outbox")
            },
        }


def test_runtime_permission_counterexample_matches_actual_policy(db):
    with db.connect() as c:
        grants = {
            op: c.execute(
                text("SELECT has_table_privilege('fao_runtime','fao.grok_operator_command',:op)"), {"op": op}
            ).scalar_one()
            for op in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
        }
    assert grants == {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False, "TRUNCATE": False}
    before = state(db)
    with pytest.raises(ProgrammingError) as caught:
        with db.begin() as c:
            c.execute(text("SET LOCAL ROLE fao_runtime"))
            c.execute(text("LOCK TABLE fao.grok_operator_command IN SHARE ROW EXCLUSIVE MODE"))
    assert caught.value.orig.sqlstate == "42501"
    assert state(db) == before


def test_runtime_enqueue_legal_but_consumer_not_legal(db):
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_runtime"))
        OperatorPort().submit(c, "pause", "runtime-enqueue-only", {}, datetime.now(UTC))
    before = state(db)
    with pytest.raises(ProgrammingError) as caught:
        with db.begin() as c:
            c.execute(text("SET LOCAL ROLE fao_runtime"))
            OperatorProcessor().process_pending(c, limit=1)
    assert caught.value.orig.sqlstate == "42501"
    assert state(db) == before


def test_exact_pause_correct_roles_and_duplicate_is_idempotent(db, monkeypatch):
    observed = []
    original_port = helper.PORT.submit
    original_consumer = helper.PROCESSOR.process_pending

    def enqueue(c, *args, **kwargs):
        observed.append(("enqueue", c.execute(text("SELECT current_user")).scalar_one()))
        return original_port(c, *args, **kwargs)

    def consume(c, *args, **kwargs):
        observed.append(("consume", c.execute(text("SELECT current_user")).scalar_one()))
        return original_consumer(c, *args, **kwargs)

    monkeypatch.setattr(helper.PORT, "submit", enqueue)
    monkeypatch.setattr(helper.PROCESSOR, "process_pending", consume)
    with db.connect() as c:
        helper.canonical(c, "pause")
        first = state(db)
        helper.canonical(c, "pause")
    assert first == state(db) == {"paused": True, "is_fenced": False, "command": 1, "task": 1, "outbox": 1}
    assert observed == [("enqueue", "fao_runtime"), ("consume", "fao_business_owner"), ("enqueue", "fao_runtime")]


def test_unrelated_pending_refuses_without_draining_or_new_effects(db):
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_runtime"))
        OperatorPort().submit(c, "pause", "unrelated-pending-do-not-drain", {}, datetime.now(UTC))
    before = state(db)
    with db.connect() as c, pytest.raises(RuntimeError, match="UNRELATED_PENDING_COMMAND"):
        helper.canonical(c, "pause")
    assert state(db) == before
    with db.connect() as c:
        assert c.execute(text("SELECT status FROM fao.grok_operator_command")).scalar_one() == "PENDING"


def test_exception_after_actual_consumer_rolls_back_entire_pause(db, monkeypatch):
    before = state(db)
    original = helper.PROCESSOR.process_pending

    def fail_after_actual_consumer(c, **kwargs):
        assert original(c, **kwargs) == 1
        raise RuntimeError("INJECTED_AFTER_DOMAIN_CONSUMPTION")

    monkeypatch.setattr(helper.PROCESSOR, "process_pending", fail_after_actual_consumer)
    with db.connect() as c, pytest.raises(RuntimeError, match="INJECTED_AFTER_DOMAIN_CONSUMPTION"):
        helper.canonical(c, "pause")
    assert state(db) == before


def test_runtime_cannot_lock_canonical_account(db):
    with db.connect() as c:
        helper.canonical(c, "pause")
    before = state(db)
    with pytest.raises(ProgrammingError) as caught:
        with db.begin() as c:
            c.execute(text("SET LOCAL ROLE fao_runtime"))
            lock_account(c, ACCOUNT.value)
    assert caught.value.orig.sqlstate == "42501"
    assert state(db) == before


def test_existing_narrow_stop_column_grants_do_not_allow_pause_or_consumer(db):
    # Migration 0026 permits only these stop columns. Table UPDATE=false alone
    # cannot establish that request_stop/clear_stop are denied.
    with db.connect() as c:
        helper.canonical(c, "pause")
        assert not c.execute(
            text("SELECT has_table_privilege('fao_runtime','fao.grok_operator_control','UPDATE')")
        ).scalar_one()
        assert c.execute(
            text("SELECT has_column_privilege('fao_runtime','fao.grok_operator_control','stop_token','UPDATE')")
        ).scalar_one()
        assert not c.execute(
            text("SELECT has_column_privilege('fao_runtime','fao.grok_operator_control','paused','UPDATE')")
        ).scalar_one()
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_runtime"))
        guard, token = request_stop(c)
        assert guard["allowed"] and token is not None
    assert state(db)["is_fenced"]
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_runtime"))
        clear_stop(c, token)
    before = state(db)
    with pytest.raises(ProgrammingError) as caught:
        with db.begin() as c:
            c.execute(text("SET LOCAL ROLE fao_runtime"))
            c.execute(text("UPDATE fao.grok_operator_control SET paused=FALSE WHERE singleton"))
    assert caught.value.orig.sqlstate == "42501"
    assert state(db) == before


def test_owner_pause_fence_control_account_guard_and_exact_clear(db):
    with db.connect() as c:
        helper.canonical(c, "pause")
        with helper.transaction(c):
            assert c.execute(text("SELECT current_user")).scalar_one() == "fao_business_owner"
            guard, own_token = request_stop(c)
            assert own_token is not None and guard["allowed"]
        assert state(db)["is_fenced"]
        with helper.transaction(c):
            lock_account(c, ACCOUNT.value)
            assert helper.PORT.service_guard(c, "stop")["allowed"]
            assert c.execute(
                text("SELECT paused AND stop_token=:token FROM fao.grok_operator_control WHERE singleton"),
                {"token": own_token},
            ).scalar_one()
            clear_stop(c, UUID(int=1))  # An unrelated token cannot clear this fence.
            assert c.execute(
                text("SELECT stop_token IS NOT NULL FROM fao.grok_operator_control WHERE singleton")
            ).scalar_one()
            clear_stop(c, own_token)
        assert state(db) == {"paused": True, "is_fenced": False, "command": 1, "task": 1, "outbox": 1}


def test_unpaused_owner_request_stop_refuses_and_changes_nothing(db):
    before = state(db)
    with db.connect() as c, helper.transaction(c):
        guard, token = request_stop(c)
        assert token is None and not guard["allowed"]
    assert state(db) == before
