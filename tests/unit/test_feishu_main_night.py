from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
from threading import RLock

import pytest
import futures_agent_os.channel_gateway.feishu_main_night as module

CONFIG = dict(
    schema_version="arch007-installed-runtime/2",
    account_id="simulation_account_00000000-0000-7636-a58b-971d39e5c4f2",
    decision_scope="main-scope",
    strategy_ref="strategy",
    instrument="DCE.I2701",
    instruments=["DCE.I2701", "DCE.LH2701"],
    config_version="pinned",
    real_routing_enabled=False,
)
START = datetime(2026, 11, 19, 13, tzinfo=UTC)
PIN = dict(
    schema_version="feishu-main-night-observation/1",
    observation_id="iron-ore-20261119-first-natural",
    instrument="DCE.I2701",
    starts_at=START.isoformat(),
    ends_at=(START + timedelta(hours=2)).isoformat(),
    config_version="pinned",
    generation=12,
)


def run(ref="first", *, offset=0, status="DEFERRED", attempt=True, qualified=True):
    at = START + timedelta(minutes=1 + offset)
    return dict(
        run_id=ref,
        created_at=at.isoformat(),
        updated_at=(at + timedelta(minutes=1)).isoformat(),
        run_status=status,
        current_stage="OPPORTUNITY_SCAN",
        producer_claim=dict(
            producer_id="internal-main",
            account_id=CONFIG["account_id"].removeprefix("simulation_account_"),
            decision_scope=CONFIG["decision_scope"],
            config_version="pinned",
            generation=12,
        ),
        snapshot=dict(
            source="qualified_ram_q4_bid_ask_quotes",
            quality_level="Q4_EXECUTION",
            expired=not qualified,
            instrument="DCE.I2701",
            account_id=CONFIG["account_id"],
            decision_scope=CONFIG["decision_scope"],
            snapshot_at=at.isoformat(),
            quote_records=[dict(as_of=(at - timedelta(seconds=5)).isoformat())],
            content_sha256="snapshot-hash",
        ),
        calls=[
            dict(
                task_key="main_select",
                status="DEFERRED",
                failure_code="ValueError",
                provider_response_observed="true",
                provider_status="completed",
                total_tokens=33000,
            )
        ]
        if attempt
        else [],
        results=[dict(decision="DEFER", summary="模型调用未通过本地校验", failure_code="ValueError")],
    )


def test_premodel_defers_skip_until_first_qualified_actual_model_attempt():
    quick = run("quick", attempt=False, qualified=False)
    chosen, reason = module.choose_outcome([quick], PIN, CONFIG, START + timedelta(minutes=2))
    assert chosen is None and reason == "WAITING_GENUINE_ANALYSIS"
    actual = run("actual", offset=10)
    chosen, reason = module.choose_outcome([quick, actual], PIN, CONFIG, START + timedelta(minutes=15))
    assert chosen == actual
    text = module.night_text(chosen, [quick, actual], PIN, "main-night:real")
    assert "此前有 1 轮在 Main 调用前结束" in text
    assert "Main 任务选择未完成／失败" in text
    assert "Main 综合判断尚未观察到调用回执" in text
    assert "合格行情快照为北京时间 21:11:00" in text
    assert "流程 actual" in text and "来源 main-night:real" in text


def test_first_active_holds_later_finished_and_holds_past_close():
    active = run("active", status="ACTIVE")
    later = run("later", offset=10)
    assert module.choose_outcome([later, active], PIN, CONFIG, START + timedelta(hours=2, minutes=4)) == (
        None,
        "WAITING_ACTIVE_FIRST_RUN",
    )
    active["run_status"] = "FAILED"
    assert module.choose_outcome([later, active], PIN, CONFIG, START + timedelta(hours=3))[0]["run_id"] == "active"


def test_close_fallback_is_truthful_and_requires_no_active():
    quick = run("quick", attempt=False, qualified=False)
    assert module.choose_outcome([quick], PIN, CONFIG, START + timedelta(hours=2)) == (
        None,
        "CLOSED_WITHOUT_QUALIFIED_MODELED_TERMINAL",
    )
    text = module.night_text(None, [quick], PIN, "main-night:closed")
    assert "0 次 Main 调用尝试" in text and "未观察到合格行情与真实 Main 调用尝试" in text
    assert (
        module.choose_outcome([], PIN, CONFIG, START + timedelta(hours=2))[1]
        == "CLOSED_WITHOUT_QUALIFIED_MODELED_TERMINAL"
    )


def test_quote_and_generation_proof_required_and_no_naive_pin():
    actual = run()
    assert module.qualified_snapshot(actual, PIN, CONFIG)
    for key, value in (("generation", 11), ("config_version", "other"), ("decision_scope", "other")):
        altered = deepcopy(actual)
        altered["producer_claim"][key] = value
        assert not module.qualified_snapshot(altered, PIN, CONFIG)
    actual["snapshot"]["quote_records"][0]["as_of"] = (START - timedelta(minutes=1)).isoformat()
    assert not module.qualified_snapshot(actual, PIN, CONFIG)
    with pytest.raises(ValueError):
        module.validate_observation(CONFIG, PIN | dict(starts_at="2026-11-19T21:00:00"))


class Result:
    def __init__(self, value=None):
        self.value = value

    def mappings(self):
        return self

    def one_or_none(self):
        return self.value

    def scalar_one(self):
        return self.value


class Queue:
    def __init__(self):
        self.states = {}
        self.messages = []
        self.now = START
        self.lock = RLock()
        self.fail = False
        self.locks = []

    def connect(self):
        return self

    def begin(self):
        return self

    def __enter__(self):
        self.lock.acquire()
        self.backup = deepcopy((self.states, self.messages))
        return self

    def __exit__(self, kind, *args):
        if kind:
            self.states, self.messages = self.backup
        self.lock.release()

    def execute(self, query, params=None):
        sql = str(query)
        if sql.startswith("SELECT state"):
            state = self.states.get(params["key"])
            return Result(dict(state=state) if state else None)
        if sql == "SELECT clock_timestamp()":
            return Result(self.now)
        if "pg_advisory_xact_lock" in sql:
            self.locks.append(params["key"])
        if sql.startswith("INSERT INTO fao.feishu_main_push_state"):
            if self.fail and params["key"].startswith("night:"):
                raise RuntimeError("checkpoint failed")
            self.states[params["key"]] = json.loads(params["state"])
        return Result()


@pytest.fixture
def setup(monkeypatch):
    q = Queue()
    runs = []

    class Store:
        def __init__(self, engine):
            pass

        def enqueue_notification(self, notification, *, connection):
            assert connection is q and notification.payload is None and notification.severity == "INFO"
            q.messages.append(notification)

    monkeypatch.setattr(module, "PostgresGatewayStore", Store)
    monkeypatch.setattr(module, "night_sources", lambda *_: deepcopy(runs))
    p = module.FeishuNightObservationProjector(object(), q, CONFIG, "chat", PIN)
    q.states[p.activity_key] = dict(version=1, seen=["historical"], last_sent_at=START.isoformat())
    return q, runs, p


def test_atomic_outbox_hourly_mark_and_restart_dedup(setup):
    q, runs, p = setup
    runs.append(run())
    q.now = START + timedelta(minutes=5)
    assert p.pending(q.now)
    before = deepcopy(q.states)
    q.fail = True
    with pytest.raises(RuntimeError):
        p.run_once()
    assert q.states == before and q.messages == []
    q.fail = False
    assert p.run_once() == 1
    assert q.states[p.activity_key]["seen"] == ["first", "historical"]
    assert q.states[p.activity_key]["last_sent_at"] == START.isoformat()
    assert q.states[p.key]["done"] is True and q.states[p.key]["status"] == "QUEUED"
    assert not p.pending(q.now)
    assert p.run_once() == 0 and len(q.messages) == 1
    assert q.locks[0] == "feishu-push:" + p.activity_key and q.locks[1] == "feishu-push:" + p.key


def test_concurrent_pollers_emit_only_one_and_only_reported_run_is_hourly_seen(setup):
    q, runs, p = setup
    runs.extend([run("first"), run("later", offset=10)])
    q.now = START + timedelta(minutes=20)
    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(lambda _: p.run_once(), range(2)))
    assert sorted(result) == [0, 1] and len(q.messages) == 1
    assert q.states[p.activity_key]["seen"] == ["first", "historical"]


def test_pending_gate_before_start_and_fallback_after_close(setup):
    q, runs, p = setup
    q.now = START - timedelta(seconds=1)
    assert not p.pending(q.now) and p.run_once() == 0
    q.now = START + timedelta(hours=2)
    assert p.run_once() == 1
    assert q.states[p.key]["reported_run_ids"] == []
    assert "记录到 0 轮自然流程" in q.messages[0].text


def test_active_after_bounded_grace_reports_unfinished_with_receipts(setup):
    q, runs, p = setup
    runs.append(run("still-active", status="ACTIVE"))
    q.now = START + timedelta(hours=2, minutes=5)
    chosen, reason = module.choose_outcome(runs, PIN, CONFIG, q.now)
    assert reason == "UNFINISHED_AFTER_CLOSE_GRACE" and chosen["observation_qualified"] is True
    assert p.run_once() == 1 and not p.pending(q.now)
    assert "仍未结束" in q.messages[0].text and "合格行情快照" in q.messages[0].text
    assert "Main 任务选择未完成／失败" in q.messages[0].text
    assert q.states[p.activity_key]["seen"] == ["historical"]
    assert q.states[p.key]["reported_run_ids"] == ["still-active"]
    assert q.states[p.key]["hourly_seen_run_ids"] == []


def test_active_without_snapshot_or_attempt_after_grace_never_claims_analysis():
    active = run(status="ACTIVE", attempt=False, qualified=False)
    active["snapshot"] = None
    chosen, reason = module.choose_outcome([active], PIN, CONFIG, START + timedelta(hours=2, minutes=6))
    text = module.night_text(chosen, [active], PIN, "main-night:unfinished")
    assert reason == "UNFINISHED_AFTER_CLOSE_GRACE" and chosen["observation_qualified"] is False
    assert "尚未核实本轮合格行情快照" in text
    assert "Main 任务选择尚未观察到调用回执" in text


def test_unfinished_night_report_does_not_suppress_later_terminal_hourly_digest(setup, monkeypatch):
    import futures_agent_os.channel_gateway.feishu_main_activity as activity_module

    q, runs, p = setup
    runs.append(run("late-terminal", status="ACTIVE"))
    q.now = START + timedelta(hours=2, minutes=5)
    assert p.run_once() == 1
    assert q.states[p.activity_key]["seen"] == ["historical"]
    runs[0]["run_status"] = "DEFERRED"
    runs[0]["updated_at"] = q.now.isoformat()
    terminal = deepcopy(runs[0]) | dict(instrument="DCE.I2701", orders=[], fills=[])

    def sources(engine, config, *, seen_run_ids, **kwargs):
        assert "late-terminal" not in seen_run_ids
        return [terminal]

    monkeypatch.setattr(activity_module, "activity_sources", sources)
    monkeypatch.setattr(activity_module, "PostgresGatewayStore", lambda engine: p.store)
    hourly = activity_module.FeishuMainActivityProjector(object(), q, CONFIG, "chat")
    assert p.run_once() == 0  # No duplicate one-shot, even after source completes.
    assert hourly.run_once() == 1
    assert len(q.messages) == 2
    assert "late-terminal" in q.states[p.activity_key]["seen"]
    assert "Main 运行简报" in q.messages[-1].text and "模型异常1轮" in q.messages[-1].text
    assert "late-terminal" not in q.messages[-1].text
    assert q.states[p.activity_key]["last_digest"]["run_ids"] == ["late-terminal"]
