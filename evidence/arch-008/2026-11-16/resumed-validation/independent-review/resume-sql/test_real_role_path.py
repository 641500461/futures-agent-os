"""Actual migrated disposable PostgreSQL role chain; synthetic product SourceFrames."""

import importlib.util
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError, OperationalError
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from futures_agent_os.decision.producer_fence import lock_account
from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor
from futures_agent_os.adapters.grok_service_control import request_stop

ROOT = Path("/Users/qiu/work/futures-agent-os")
DIR = ROOT / "evidence/arch-008/2026-11-16/resumed-validation/deployment"
spec = importlib.util.spec_from_file_location("resume_offline_schema_for_real_sql", DIR / "test_canonical_resume.py")
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
r = fixtures.resume
URL = os.environ["ARCH008_DEPLOYMENT_TEST_DB_URL"]
parsed = make_url(URL)
assert parsed.database.startswith("fao_arch004_shadow_") and parsed.query.get("host") == "/tmp"


@pytest.fixture
def db(monkeypatch):
    engine = create_engine(URL, hide_parameters=True)
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(
            text("TRUNCATE fao.grok_simulation_account,fao.grok_operator_control,fao.grok_operator_command CASCADE")
        )
        PersistentSimulation().initialize(
            c, EntityId("simulation_account", UUID(r.MANIFEST["account_id"])), RecordedAt.from_datetime(fixtures.NOW)
        )
        OperatorPort().submit(c, "pause", r.MANIFEST["pause_request"], {}, fixtures.NOW)
        assert OperatorProcessor().process_pending(c, now=fixtures.NOW, limit=1) == 1
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_checkpoint_owner"))
        c.execute(
            text(
                "TRUNCATE agent_checkpoint.v3_autonomy_workflow_run,agent_shadow.artifact,agent_shadow.expert_trace CASCADE"
            )
        )
        for instrument in r.INSTRUMENTS:
            row = fixtures.fixture(instrument)
            row["run_id"] = str(uuid4())
            params = {
                "run": UUID(row["run_id"]),
                "origin": row["trigger_origin"],
                "payload": json.dumps(row["trigger_payload"]),
                "content": json.dumps(row["content"]),
                "created": row["created_at"],
                "recorded": row["recorded_at"],
                "claim": json.dumps({"producer_claim": row["claim"]}),
                "key": str(uuid4()),
            }
            c.execute(
                text("""INSERT INTO agent_checkpoint.v3_autonomy_workflow_run
            (run_id,trigger_origin,trigger_idempotency_key,trigger_payload,trigger_canonical,trigger_sha256,state_references_sha256,created_at,updated_at)
            VALUES(:run,:origin,:key,CAST(:payload AS jsonb),:payload,repeat('a',64),repeat('b',64),:created,:created)"""),
                params,
            )
            c.execute(
                text("""INSERT INTO agent_shadow.artifact(run_id,kind,content,content_sha256,recorded_at)
            VALUES(:run,'SNAPSHOT',CAST(:content AS jsonb),repeat('c',64),:recorded)"""),
                params,
            )
            c.execute(
                text("""INSERT INTO agent_shadow.expert_trace(run_id,task_key,request_sha256,content,content_sha256,recorded_at)
            VALUES(:run,'arch007:producer-claim',repeat('d',64),CAST(:claim AS jsonb),repeat('e',64),:created)"""),
                params,
            )
    yield engine
    engine.dispose()


def control(c):
    return r.select(
        c, "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"
    )[0]


def counts(db):
    with db.connect() as c:
        return tuple(
            c.execute(text(f"SELECT count(*) FROM fao.grok_operator_{t}")).scalar_one()
            for t in ("command", "task", "outbox")
        )


def test_real_owner_cannot_read_checkpoint_but_agent_read_restores_owner(db):
    with pytest.raises(ProgrammingError) as caught:
        with db.begin() as c:
            c.execute(text("SET LOCAL ROLE fao_business_owner"))
            r.current_sources(c)
    assert caught.value.orig.sqlstate == "42501"
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        lock_account(c, UUID(r.MANIFEST["account_id"]))
        rows = r.source_read(c, True)
        assert len(rows) == 2 and len(r.validate_pair(rows, fixtures.NOW)) == 2
        assert c.execute(text("SELECT current_user")).scalar_one() == "fao_business_owner"
        with pytest.raises(OperationalError) as blocked:
            with db.begin() as other:
                other.execute(text("SET LOCAL ROLE fao_business_owner"))
                other.execute(text("SET LOCAL lock_timeout='100ms'"))
                request_stop(other)
        assert blocked.value.orig.sqlstate == "55P03"


def test_real_same_transaction_source_read_and_runtime_enqueue_owner_resume_replay(db, monkeypatch):
    roles = []
    port = r.OperatorPort.submit
    consumer = r.OperatorProcessor.process_pending

    def enqueue(self, c, *a, **kw):
        roles.append(("enqueue", c.execute(text("SELECT current_user")).scalar_one()))
        return port(self, c, *a, **kw)

    def consume(self, c, *a, **kw):
        roles.append(("consume", c.execute(text("SELECT current_user")).scalar_one()))
        return consumer(self, c, *a, **kw)

    monkeypatch.setattr(r.OperatorPort, "submit", enqueue)
    monkeypatch.setattr(r.OperatorProcessor, "process_pending", consume)
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        lock_account(c, UUID(r.MANIFEST["account_id"]))
        rows = r.source_read(c, True)
        r.validate_pair(rows, fixtures.NOW)
        assert r.consume_exact_resume(c, control(c)) == "COMPLETED"
        assert control(c) == {"paused": False, "fenced": False, "request_id": r.MANIFEST["resume_request"]}
    assert roles == [("enqueue", "fao_runtime"), ("consume", "fao_business_owner")]
    before = counts(db)
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        lock_account(c, UUID(r.MANIFEST["account_id"]))
        assert r.consume_exact_resume(c, control(c)) == "ALREADY_COMPLETED_NO_NEW_EFFECT"
    assert counts(db) == before and len(roles) == 2


def test_later_pause_and_unrelated_command_refuse_without_mutation(db):
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(text("UPDATE fao.grok_operator_control SET request_id='later-pause'"))
    before = counts(db)
    with pytest.raises(r.ResumeGuardError, match="LATER_OR_UNEXPECTED"):
        with db.begin() as c:
            c.execute(text("SET LOCAL ROLE fao_business_owner"))
            r.consume_exact_resume(c, control(c))
    assert counts(db) == before
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(text("UPDATE fao.grok_operator_control SET request_id=:req"), {"req": r.MANIFEST["pause_request"]})
        OperatorPort().submit(c, "pause", "unrelated-pending", {}, fixtures.NOW)
    before = counts(db)
    with pytest.raises(r.ResumeGuardError, match="UNRELATED_PENDING"):
        with db.begin() as c:
            c.execute(text("SET LOCAL ROLE fao_business_owner"))
            r.consume_exact_resume(c, control(c))
    assert counts(db) == before


def test_source_validation_failure_or_post_consume_exception_roll_back_all(db):
    before = counts(db)
    with pytest.raises(RuntimeError, match="INJECTED_AFTER_CONSUME"):
        with db.begin() as c:
            c.execute(text("SET LOCAL ROLE fao_business_owner"))
            lock_account(c, UUID(r.MANIFEST["account_id"]))
            r.validate_pair(r.source_read(c, True), fixtures.NOW)
            r.consume_exact_resume(c, control(c))
            raise RuntimeError("INJECTED_AFTER_CONSUME")
    assert counts(db) == before
    with db.connect() as c:
        assert control(c) == {"paused": True, "fenced": False, "request_id": r.MANIFEST["pause_request"]}


def test_readonly_default_source_query_never_mutates(db):
    before = counts(db)
    with db.connect() as c:
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        rows = r.source_read(c, False)
        r.validate_pair(rows, fixtures.NOW)
        assert c.execute(text("SELECT current_setting('transaction_read_only')")).scalar_one() == "on"
        c.rollback()
    assert counts(db) == before
