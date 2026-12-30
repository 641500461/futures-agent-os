"""Independent real disposable SQL probes; no service or production endpoint."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from test_deployment_owner_permissions import db as db, helper, state, ACCOUNT
from futures_agent_os.adapters.grok_service_control import request_stop, clear_stop
from futures_agent_os.decision.producer_fence import lock_account


def test_owner_fence_rollback_never_leaves_phantom_stop(db):
    with db.connect() as c:
        helper.canonical(c, "pause")
        before = state(db)
        with pytest.raises(RuntimeError, match="after-fence-before-commit"):
            with helper.transaction(c):
                guard, own_token = request_stop(c)
                assert guard["allowed"] and own_token is not None
                raise RuntimeError("after-fence-before-commit")
        assert state(db) == before


def test_clear_rollback_preserves_committed_own_fence_and_pause(db):
    with db.connect() as c:
        helper.canonical(c, "pause")
        with helper.transaction(c):
            guard, own_token = request_stop(c)
            assert guard["allowed"]
        before = state(db)
        assert before["paused"] and before["is_fenced"]
        with pytest.raises(RuntimeError, match="after-clear-before-commit"):
            with helper.transaction(c):
                lock_account(c, ACCOUNT.value)
                clear_stop(c, own_token)
                raise RuntimeError("after-clear-before-commit")
        assert state(db) == before
        with helper.transaction(c):
            lock_account(c, ACCOUNT.value)
            clear_stop(c, own_token)
        assert state(db)["paused"] and not state(db)["is_fenced"]


def test_domain_control_lock_really_serializes_owner_fence_operations(db):
    with db.connect() as c:
        helper.canonical(c, "pause")
        with helper.transaction(c):
            lock_account(c, ACCOUNT.value)
            with pytest.raises(OperationalError) as caught:
                with db.begin() as other:
                    other.execute(text("SET LOCAL ROLE fao_business_owner"))
                    other.execute(text("SET LOCAL lock_timeout='100ms'"))
                    request_stop(other)
            assert caught.value.orig.sqlstate == "55P03"
        assert state(db)["paused"] and not state(db)["is_fenced"]


def test_runtime_privileges_unchanged_for_all_owner_tables(db):
    with db.connect() as c:
        for name in [
            "grok_simulation_account",
            "grok_operator_control",
            "grok_operator_command",
            "grok_operator_task",
            "grok_operator_outbox",
        ]:
            assert (
                c.execute(
                    text("SELECT has_table_privilege('fao_runtime',:name,'UPDATE')"), {"name": "fao." + name}
                ).scalar_one()
                is False
            )
        assert c.execute(text("SELECT current_database()")).scalar_one().startswith("fao_arch004_shadow_")
        for column in ["stop_token", "stop_requested_at", "stop_ack_token", "stop_ack_at"]:
            assert (
                c.execute(
                    text("SELECT has_column_privilege('fao_runtime','fao.grok_operator_control',:column,'UPDATE')"),
                    {"column": column},
                ).scalar_one()
                is True
            )
        assert (
            c.execute(
                text("SELECT has_column_privilege('fao_runtime','fao.grok_operator_control','paused','UPDATE')")
            ).scalar_one()
            is False
        )
