from copy import deepcopy

import pytest

from futures_agent_os.channel_gateway.feishu_main_push import (
    binding_key,
    committed_sources,
    notification_text,
    project_changes,
)

CONFIG = dict(
    schema_version="arch007-installed-runtime/2",
    account_id="simulation_account_00000000-0000-7636-a58b-971d39e5c4f2",
    decision_scope="main-simulation",
    strategy_ref="strategy-v1",
    instrument="DCE.LH2701",
    instruments=["DCE.LH2701", "DCE.I2701"],
    config_version="current",
    real_routing_enabled=False,
)
INSTRUMENTS = tuple(CONFIG["instruments"])


def source(ref, kind="MODEL_CALL", at="2026-11-19T00:01:00+00:00", instrument="DCE.LH2701", **facts):
    return dict(source_ref=ref, kind=kind, recorded_at=at, instrument=instrument, facts=facts)


def call(ref, at="2026-11-19T00:01:00+00:00", role="main_synthesize", **facts):
    return source(ref, at=at, task_key=role, status="COMPLETED", failure_code=None, **facts)


def test_initial_snapshot_no_historical_flood_and_repeat_no_trade_suppressed():
    old = [call("old", decision="TRADE", summary="historical proposal"), source("fill-old", "FILL", quantity="1")]
    state, changes = project_changes(None, old, INSTRUMENTS)
    assert changes == []
    state, changes = project_changes(state, old + [call("new", decision="NO_TRADE")], INSTRUMENTS)
    assert changes == []
    assert set(state["seen"]) == {"old", "fill-old", "new"}
    assert project_changes(state, old, INSTRUMENTS)[1] == []


def test_fault_and_recovery_dedup_per_role_and_not_defer():
    state, _ = project_changes(None, [], INSTRUMENTS)
    failed = source("failed", task_key="strategy", status="FAILED", failure_code="TransportClosedError")
    state, changes = project_changes(state, [failed], INSTRUMENTS)
    assert [c["kind"] for c in changes] == ["MODEL_FAULT"]
    repeated = source("failed-again", at="2026-11-19T00:02:00+00:00", **failed["facts"])
    state, changes = project_changes(state, [failed, repeated], INSTRUMENTS)
    assert changes == []
    recovered = call("recovered", at="2026-11-19T00:03:00+00:00", role="strategy", decision="DEFER")
    state, changes = project_changes(state, [failed, repeated, recovered], INSTRUMENTS)
    assert [c["kind"] for c in changes] == ["MODEL_RECOVERY"]
    # A late old failure cannot undo recovery or produce a stale alert.
    late = source("late-old", at="2026-11-19T00:02:30+00:00", **failed["facts"])
    state, changes = project_changes(state, [failed, repeated, recovered, late], INSTRUMENTS)
    assert changes == []
    assert state["health"]["DCE.LH2701:strategy"]["failure"] is None


def test_new_instrument_baselines_its_own_history_without_resetting_existing_scope():
    old = [call("lh", decision="NO_TRADE")]
    state, _ = project_changes(None, old, ("DCE.LH2701",))
    incoming = source("old-i-fill", "FILL", instrument="DCE.I2701", quantity="1")
    current = source("new-lh-fill", "FILL", quantity="2")
    state, changes = project_changes(state, old + [incoming, current], INSTRUMENTS)
    assert [c["source_ref"] for c in changes] == ["new-lh-fill"]
    later = source("new-i-fill", "FILL", instrument="DCE.I2701", quantity="1")
    assert [c["source_ref"] for c in project_changes(state, old + [incoming, current, later], INSTRUMENTS)[1]] == [
        "new-i-fill"
    ]


def test_generation_change_and_late_commit_are_not_lost():
    state, _ = project_changes(None, [call("newer", at="2026-11-19T00:05:00+00:00", decision="NO_TRADE")], INSTRUMENTS)
    late = call("old-generation-late-commit", decision="TRADE", summary="previous generation important proposal")
    state, changes = project_changes(state, [late], INSTRUMENTS)
    assert [c["source_ref"] for c in changes] == [late["source_ref"]]
    assert project_changes(state, [late], INSTRUMENTS)[1] == []


def test_mutable_order_changes_and_control_cycles_are_distinct():
    order = source("order", "ORDER", status="WORKING", quantity="1")
    control = source("control", "CONTROL", instrument="", paused=False)
    state, _ = project_changes(None, [order, control], INSTRUMENTS)
    original = deepcopy(state)
    state, first = project_changes(
        state,
        [order | dict(facts=order["facts"] | dict(status="FILLED")), control | dict(facts=dict(paused=True))],
        INSTRUMENTS,
    )
    assert {c["kind"] for c in first} == {"ORDER", "CONTROL"}
    state, second = project_changes(state, [control], INSTRUMENTS)
    assert len(second) == 1
    assert second[0]["sequence"] > max(c["sequence"] for c in first)
    assert original["seen"]["control"] != state["seen"]["control"] or state["sequence"] > original["sequence"]


def test_repeated_positive_judgment_suppressed_but_new_opportunity_after_no_trade_pushes():
    state, _ = project_changes(None, [], INSTRUMENTS)
    positive = call("a", decision="TRADE", summary="opportunity")
    state, changes = project_changes(state, [positive], INSTRUMENTS)
    assert len(changes) == 1
    same = call("b", at="2026-11-19T00:02:00+00:00", decision="TRADE", summary="opportunity")
    state, changes = project_changes(state, [same], INSTRUMENTS)
    assert changes == []
    state, _ = project_changes(state, [call("c", at="2026-11-19T00:03:00+00:00", decision="NO_TRADE")], INSTRUMENTS)
    _, changes = project_changes(
        state, [call("d", at="2026-11-19T00:04:00+00:00", decision="TRADE", summary="opportunity")], INSTRUMENTS
    )
    assert len(changes) == 1


def test_binding_stable_across_config_but_exact_chat_account_scope():
    key = binding_key(CONFIG, "chat-1")
    assert key == binding_key(CONFIG | dict(config_version="next"), "chat-1")
    assert key != binding_key(CONFIG, "chat-2")
    assert key != binding_key(CONFIG | dict(decision_scope="other"), "chat-1")
    with pytest.raises(ValueError):
        binding_key(CONFIG | dict(real_routing_enabled=True), "chat-1")


def test_text_includes_copyable_ref_time_and_simulation_boundary():
    item = source("execution-fill:123", "FILL", quantity="1", price="100", fee="2")
    result = notification_text(item)
    assert "来源 execution-fill:123" in result
    assert "DCE.LH2701" in result and item["recorded_at"] in result
    assert "仅研究与模拟" in result


class Result:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return iter(self.rows)


class SourceConnection:
    def __init__(self, *, mismatch=False):
        self.queries = []
        self.mismatch = mismatch

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execution_options(self, **options):
        assert options == dict(isolation_level="REPEATABLE READ")
        return self

    def begin(self):
        return self

    def execute(self, query, params=None):
        sql = str(query)
        self.queries.append((sql, dict(params or {})))
        rows = []
        if "feishu-push:binding" in sql:
            rows = [
                dict(
                    producer_id="internal-main",
                    config_version="wrong" if self.mismatch else "current",
                    generation=7,
                    state="ACTIVE",
                    updated_at="today",
                )
            ]
        elif "feishu-push:strategy" in sql:
            rows = [dict(present=1)]
        elif "feishu-push:account" in sql:
            rows = [dict(config_sha256="risk-config", updated_at="today")]
        return Result(rows)

    def connect(self):
        return self


def test_all_source_sql_is_read_only_exact_scope_and_no_generation_filter():
    engine = SourceConnection()
    result = committed_sources(engine, CONFIG)
    assert {item["kind"] for item in result} == {"PRODUCER", "RISK_CONFIG"}
    assert engine.queries[0][0] == "SET TRANSACTION READ ONLY"
    for query, _ in engine.queries:
        assert not any(word in query.upper().split() for word in ("INSERT", "UPDATE", "DELETE"))
    calls, params = next(pair for pair in engine.queries if "feishu-push:calls" in pair[0])
    assert "producer-claim" in calls and "decision_scope'=:scope" in calls
    assert "generation" not in calls and "config_version" not in calls
    assert params["instruments"] == CONFIG["instruments"]
    assert params["account"] == CONFIG["account_id"].removeprefix("simulation_account_")
    with pytest.raises(ValueError, match="EXACT_INSTALLED_INTERNAL_CONFIG_REQUIRED"):
        committed_sources(SourceConnection(mismatch=True), CONFIG)


def test_projector_atomically_queues_plaintext_and_checkpoint_and_retries(monkeypatch):
    import json
    import futures_agent_os.channel_gateway.feishu_main_push as module

    class QueueResult:
        def __init__(self, row=None):
            self.row = row

        def mappings(self):
            return self

        def one_or_none(self):
            return self.row

    class Queue:
        def __init__(self):
            self.state = None
            self.messages = []
            self.fail = False
            self.calls = []

        def begin(self):
            return self

        def __enter__(self):
            self.backup = deepcopy((self.state, self.messages))
            return self

        def __exit__(self, kind, *args):
            if kind:
                self.state, self.messages = self.backup

        def execute(self, query, params):
            sql = str(query)
            self.calls.append(sql)
            if sql.startswith("SELECT state"):
                assert "pg_advisory_xact_lock" in self.calls[-2]
                return QueueResult(dict(state=self.state) if self.state else None)
            if sql.startswith("INSERT INTO fao.feishu_main_push_state"):
                if self.fail:
                    raise RuntimeError("checkpoint write failure")
                self.state = json.loads(params["state"])
            return QueueResult()

    class Store:
        def __init__(self, engine):
            self.engine = engine

        def enqueue_notification(self, notification, *, connection):
            assert connection is self.engine
            assert notification.payload is None
            assert notification.channel == "feishu"
            assert notification.idempotency_key.startswith("feishu-main:")
            self.engine.messages.append(notification)
            return True

    incoming = []
    queue = Queue()
    monkeypatch.setattr(module, "committed_sources", lambda *_, **__: incoming)
    monkeypatch.setattr(module, "PostgresGatewayStore", Store)
    projector = module.FeishuMainPushProjector(object(), queue, CONFIG, "chat-1")
    assert projector.run_once() == 0
    initial = deepcopy(queue.state)
    incoming.append(source("fill-after-bootstrap", "FILL", quantity="1"))
    queue.fail = True
    with pytest.raises(RuntimeError, match="checkpoint write failure"):
        projector.run_once()
    assert queue.messages == [] and queue.state == initial
    queue.fail = False
    assert projector.run_once() == 1
    assert len(queue.messages) == 1
    writes = sum(sql.startswith("INSERT INTO fao.feishu_main_push_state") for sql in queue.calls)
    assert projector.run_once() == 0
    assert sum(sql.startswith("INSERT INTO fao.feishu_main_push_state") for sql in queue.calls) == writes
    # Restart + changed config identity uses the stable checkpoint.
    restarted = module.FeishuMainPushProjector(object(), queue, CONFIG | dict(config_version="next"), "chat-1")
    assert restarted.run_once() == 0
    assert len(queue.messages) == 1


def test_human_text_has_chinese_field_labels_and_no_raw_engine_status():
    text = notification_text(
        source("simulation-order:1", "ORDER", direction="LONG", quantity="1", status="FILLED", stop_price="90")
    )
    assert "方向：多头" in text and "状态：全部成交" in text and "止损价：90" in text
    assert "status" not in text and "FILLED" not in text and "quantity" not in text


def test_seen_model_identities_materialize_before_heavy_json_without_time_cutoff():
    engine = SourceConnection()
    known = ("main-call:00000000-0000-0000-0000-000000000001:main_synthesize",)
    committed_sources(engine, CONFIG, known_model_call_refs=known)
    query, params = next(pair for pair in engine.queries if "feishu-push:calls" in pair[0])
    candidate, projected = query.split(") SELECT /* feishu-push:calls */", 1)
    assert "AS MATERIALIZED" in candidate
    assert "content->" not in candidate
    assert "known_model_call_refs" in candidate and "ANY" in candidate
    assert "recorded_at>" not in candidate and "recorded_at<" not in candidate
    assert "content->" in projected
    assert params["known_model_call_refs"] == list(known)
    assert "generation" not in query


def test_latest_main_sql_bounds_per_contract_before_model_json():
    engine = SourceConnection()
    committed_sources(engine, CONFIG, latest_main_candidate_limit=20)
    query, params = next(pair for pair in engine.queries if "feishu-push:calls" in pair[0])
    candidate, _ = query.split(") SELECT /* feishu-push:calls */", 1)
    assert "row_number() OVER(PARTITION BY" in candidate
    assert "recency<=:latest_limit" in candidate
    assert "t.content->" not in candidate
    assert params["latest_limit"] == 20


def test_exact_lookup_ref_is_bound_inside_materialization():
    engine = SourceConnection()
    ref = "main-call:00000000-0000-0000-0000-000000000001:main_synthesize"
    committed_sources(engine, CONFIG, model_call_ref=ref)
    query, params = next(pair for pair in engine.queries if "feishu-push:calls" in pair[0])
    candidate, _ = query.split(") SELECT /* feishu-push:calls */", 1)
    assert "task_key=CAST(:model_call_ref AS text)" in candidate
    assert params["model_call_ref"] == ref


def test_quiet_policy_marks_proposals_seen_but_keeps_actionable_facts():
    state, _ = project_changes(None, [], INSTRUMENTS)
    proposals = [
        call("candidate", decision="CANDIDATE", summary="one"),
        call("trade", at="2026-11-19T00:02:00+00:00", decision="TRADE", summary="two"),
        call("withdrawn", at="2026-11-19T00:03:00+00:00", decision="NO_TRADE"),
    ]
    state, changes = project_changes(state, proposals, INSTRUMENTS, routine_decisions=False)
    assert changes == [] and set(state["seen"]) == {p["source_ref"] for p in proposals}
    assert project_changes(state, proposals, INSTRUMENTS, routine_decisions=False)[1] == []
    facts = [
        source(k, k, **f)
        for k, f in [
            ("PLAN_RESOLUTION", dict(outcome="RESOLVED", reason="ok")),
            ("ORDER", dict(status="WORKING")),
            ("FILL", dict(quantity="1")),
            ("CONTROL", dict(paused=True)),
            ("SERVICE", dict(status="ERROR")),
            ("RISK_CONFIG", dict(config_sha256="changed")),
        ]
    ]
    facts.append(call("attention", at="2026-11-19T00:04:00+00:00", decision="ESCALATE"))
    state, changes = project_changes(state, facts, INSTRUMENTS, routine_decisions=False)
    assert {c["kind"] for c in changes} == {
        "PLAN_RESOLUTION",
        "ORDER",
        "FILL",
        "CONTROL",
        "SERVICE",
        "RISK_CONFIG",
        "MAIN_DECISION",
    }
    # The same mutable protection record must still notify on a later change.
    lot = source("lot", "PROTECTION", stop_price="100")
    state, _ = project_changes(state, [lot], INSTRUMENTS, routine_decisions=False)
    _, changes = project_changes(
        state, [lot | dict(facts=dict(stop_price="101"))], INSTRUMENTS, routine_decisions=False
    )
    assert [c["kind"] for c in changes] == ["PROTECTION"]
