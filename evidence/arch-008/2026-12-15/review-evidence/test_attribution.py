from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import json

import pytest

spec = importlib.util.spec_from_file_location("isolated_attribution", Path(__file__).with_name("attribution.py"))
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Result:
    def mappings(self):
        return self

    def one(self):
        return {"workflow_runs": 2, "direct_orders": 1, "protection_orders": 1, "unexpected_private": "SECRET"}


class Connection:
    def __init__(self):
        self.calls = []

    def execute(self, statement, params):
        self.calls.append((str(statement), params))
        return Result()


def params():
    return {
        "start": datetime(2026, 12, 15, tzinfo=timezone.utc),
        "end": datetime(2026, 12, 16, tzinfo=timezone.utc),
        "scope": "main-lh-i-simulation",
    }


def test_counts_only_and_bound_single_select():
    c = Connection()
    output = module.attribution(c, params())
    assert output["counts"]["workflow_runs"] == 2
    assert output["counts"]["direct_orders"] == 1
    assert output["counts"]["protection_orders"] == 1
    assert "SECRET" not in json.dumps(output)
    assert len(c.calls) == 1
    sql, bound = c.calls[0]
    assert bound == params()
    assert sql.lstrip().startswith("WITH")
    assert "INSERT " not in sql and "UPDATE " not in sql and "DELETE " not in sql
    assert "request_key='arch007:'||r.run_id::text" in sql
    assert "producer_run_ref'='arch007:'||r.run_id::text||':'||v.role" in sql
    assert "COUNT(DISTINCT" in sql
    assert "l.recorded_at>=:start AND l.recorded_at<:end" in sql
    assert "source#>>'{entry,order_id}'" in sql
    assert "o.expires_at>=:start AND o.expires_at<:end" not in sql
    assert "f.filled_at>=:start AND f.filled_at<:end" in sql


@pytest.mark.parametrize(
    "change",
    [
        {"scope": "other"},
        {"start": datetime(2026, 12, 15)},
        {"end": datetime(2026, 12, 14, tzinfo=timezone.utc)},
        {"start": None},
    ],
)
def test_invalid_window_never_queries(change):
    c = Connection()
    p = params()
    p.update(change)
    with pytest.raises(ValueError):
        module.attribution(c, p)
    assert not c.calls


def test_synthetic_relational_attribution_excludes_other_scopes_and_old_events():
    # In-memory SQLite only, with PostgreSQL JSON/cast spelling adapted locally.
    # This exercises relational semantics without contacting a running database.
    from sqlalchemy import create_engine, text

    engine = create_engine("sqlite:///:memory:")
    with engine.connect() as c:
        for schema in ("fao", "agent_shadow", "agent_checkpoint"):
            c.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {schema}")
        definitions = {
            "agent_checkpoint.v3_autonomy_workflow_run": "run_id TEXT,trigger_payload TEXT,created_at TEXT",
            "fao.arch_trade_intent": "request_key TEXT,recorded_at TEXT,order_id TEXT,outcome TEXT",
            "fao.grok_simulation_order": "order_id TEXT,plan_id TEXT,account_id TEXT,accepted_at TEXT,source_ref TEXT,request_key TEXT",
            "fao.grok_simulation_fill": "fill_id TEXT,order_id TEXT,filled_at TEXT",
            "fao.grok_simulation_ledger": "fill_id TEXT,recorded_at TEXT",
            "agent_shadow.expert_trace": "run_id TEXT,recorded_at TEXT,task_key TEXT",
            "agent_shadow.full_plan_review": "recorded_at TEXT,content TEXT,role TEXT",
            "fao.arch_learning_episode": "episode_key TEXT,source TEXT,account_id TEXT,reviewed_at TEXT",
            "fao.arch_learning_freeze": "episode_key TEXT,frozen_at TEXT",
            "fao.arch_learning_result": "episode_key TEXT,recorded_at TEXT",
        }
        for table, fields in definitions.items():
            c.exec_driver_sql(f"CREATE TABLE {table} ({fields})")
        now, old = "2026-12-15 12:00:00", "2026-12-14 12:00:00"

        def insert(table, **values):
            c.execute(
                text(f"INSERT INTO {table} ({','.join(values)}) VALUES ({','.join(':' + k for k in values)})"), values
            )

        for run, scope, timestamp in [
            ("r1", "main-lh-i-simulation", now),
            ("r2", "other", now),
            ("old", "main-lh-i-simulation", old),
            ("alias", "main-lh-i-simulation", now),
        ]:
            insert(
                "agent_checkpoint.v3_autonomy_workflow_run",
                run_id=run,
                trigger_payload=json.dumps({"account_id": "simulation_account_a", "decision_scope": scope}),
                created_at=timestamp,
            )
        for run, order in [("r1", "d"), ("r2", "foreign"), ("old", "past"), ("alias", "d")]:
            insert(
                "fao.arch_trade_intent",
                request_key="arch007:" + run,
                recorded_at=now,
                order_id=order,
                outcome="RESOLVED",
            )
        for order, plan, stamp, source in [
            ("d", "plan", now, "local-simulation:grok-002"),
            ("foreign", "other", now, "local-simulation:grok-002"),
            ("past", "past", old, "local-simulation:grok-002"),
            ("p", "plan", old, "local-simulation:protection"),
        ]:
            insert(
                "fao.grok_simulation_order",
                order_id=order,
                plan_id=plan,
                account_id="a",
                accepted_at=stamp,
                source_ref=source,
                request_key="protection:lot:snapshot" if order == "p" else order,
            )
        for fill, order, stamp in [
            ("f1", "d", now),
            ("f2", "p", now),
            ("f3", "foreign", now),
            ("f4", "past", now),
            ("f0", "d", old),
        ]:
            insert("fao.grok_simulation_fill", fill_id=fill, order_id=order, filled_at=stamp)
            insert("fao.grok_simulation_ledger", fill_id=fill, recorded_at=stamp)
        for run in ("r1", "r2", "old"):
            insert("agent_shadow.expert_trace", run_id=run, recorded_at=now, task_key="strategy")
            insert(
                "agent_shadow.full_plan_review",
                recorded_at=now,
                content=json.dumps({"producer_run_ref": "arch007:" + run + ":risk"}),
                role="risk",
            )
        for episode, order in [("mine", "d"), ("other", "foreign")]:
            insert(
                "fao.arch_learning_episode",
                episode_key=episode,
                source=json.dumps({"entry": {"order_id": order}}),
                account_id="a",
                reviewed_at=now,
            )
            insert("fao.arch_learning_freeze", episode_key=episode, frozen_at=now)
            insert("fao.arch_learning_result", episode_key=episode, recorded_at=now)

        class AdaptedConnection:
            def execute(self, statement, bound):
                sql = (
                    str(statement)
                    .replace("::text", "")
                    .replace("e.source#>>'{entry,order_id}'", "json_extract(e.source,'$.entry.order_id')")
                )
                bound = {k: v.strftime("%Y-%m-%d %H:%M:%S") if isinstance(v, datetime) else v for k, v in bound.items()}
                return c.execute(text(sql), bound)

        counts = module.attribution(AdaptedConnection(), params())["counts"]
        assert counts["workflow_runs"] == 2
        assert counts["intent_records"] == 2
        assert counts["direct_orders"] == 1  # Alias did not duplicate order/fill/ledger.
        assert counts["protection_orders"] == 1  # accepted_at is OLD, fill is current.
        assert counts["direct_fills"] == 1 and counts["protection_fills"] == 1
        assert counts["ledger_entries"] == 2
        assert counts["expert_traces"] == 1 and counts["full_plan_reviews"] == 1
        assert counts["learning_reviews"] == 1 and counts["learning_freezes"] == 1 and counts["learning_results"] == 1
        assert counts["account_context_orders_not_cohort"] == 1  # Other-scope order, not scope attribution.
