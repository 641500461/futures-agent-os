from datetime import UTC, datetime
import json

import pytest

from futures_agent_os.channel_gateway.operator_overview import decision_explanation, market_explanation, overview

NOW = datetime(2026, 11, 9, 6, 30, tzinfo=UTC)
CONFIG = {
    "account_id": "simulation_account_00000000-0000-7ab7-8a7f-87706400befa",
    "decision_scope": "prod-ag2612-simulation",
    "strategy_ref": "grok-bot-discretionary-v1",
    "instrument": "SHFE.AG2612",
    "config_version": "current",
}


class Result:
    def __init__(self, values):
        self.values = values

    def mappings(self):
        return self

    def __iter__(self):
        return iter(self.values)

    def one_or_none(self):
        return self.values[0] if self.values else None


class Connection:
    def __init__(self, *, mismatch=False, unavailable=False, fail=False):
        self.calls = []
        self.mismatch, self.unavailable, self.fail = mismatch, unavailable, fail
        self.options = None

    def execution_options(self, **kwargs):
        self.options = kwargs
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def begin(self):
        return self

    def execute(self, statement, params=None):
        q = str(statement)
        self.calls.append((q, dict(params or {})))
        if self.fail and "grok_simulation_market_event" in q:
            raise RuntimeError("database unavailable")
        values = []
        if "SELECT producer_id,config_version" in q:
            values = [{"producer_id": "internal-main", "config_version": "wrong" if self.mismatch else "current"}]
        elif "transaction_timestamp()" in q:
            values = [{"cutoff": NOW, "read_only": "on", "isolation": "repeatable read"}]
        elif "SELECT producer_id,generation" in q:
            values = [
                {
                    "producer_id": "internal-main",
                    "generation": 20,
                    "state": "ACTIVE",
                    "config_version": "current",
                    "updated_at": NOW,
                }
            ]
        elif "SELECT 1 FROM fao.arch_producer_strategy" in q:
            values = [{"one": 1}]
        elif "SELECT account_id,daily_trading_date" in q:
            values = [{"account_id": CONFIG["account_id"], "daily_trading_date": "2026-11-09"}]
        elif "SELECT status,started_at" in q and not self.unavailable:
            values = [{"status": "RECOVERING"}]
        elif "SELECT count(*) AS historical_total" in q:
            values = [{"historical_total": 2, "since_resume": None, "since_current_generation": 0}]
        elif "AS reviewed_total" in q:
            values = [{"reviewed_total": 0, "since_resume": None, "frozen_total": 0, "result_total": 0}]
        elif "SELECT count(*) AS total FROM fao.grok_simulation_lot" in q:
            values = [{"total": 0}]
        elif "count(r.outbox_id) AS sent" in q:
            values = [{"total": 787, "sent": 134, "unsent": 653, "pending": 584, "in_flight": 69, "expired_leases": 69}]
        elif "max(a.started_at)" in q:
            values = [{"latest_pull": None}]
        return Result(values)


class Engine:
    def __init__(self, **kwargs):
        self.connection = Connection(**kwargs)

    def connect(self):
        return self.connection


def test_one_readonly_snapshot_and_scoped_queries():
    e = Engine()
    result = overview(e, CONFIG)
    assert result["snapshot"]["read_only"] == "on"
    assert e.connection.options == {"isolation_level": "REPEATABLE READ"}
    sql = [q for q, _ in e.connection.calls]
    assert sql[0] == "SET TRANSACTION READ ONLY"
    assert all(
        q.lstrip().startswith(("SELECT", "SET TRANSACTION READ ONLY", "SET LOCAL statement_timeout")) for q in sql
    )
    workflow = [q for q in sql if "FROM agent_checkpoint.v3_autonomy_workflow_run r" in q]
    assert workflow
    for q in workflow:
        assert "'decision_scope'=:scope" in q
        assert "'instrument')=:instrument" in q
        assert "'config_version'=:config" in q
        assert "'generation'=CAST(:generation AS text)" in q
    bot = next(q for q in sql if "count(r.outbox_id) AS sent" in q)
    assert "LIMIT" not in bot and "binding_key'=:key" in bot
    assert result["Bot为什么没反馈"]["total"] == 787
    assert result["Bot为什么没反馈"]["unsent"] == 653


def test_history_and_unknown_resume_are_not_new_trades():
    result = overview(Engine(), CONFIG)
    fills = result["有没有交易"]["historical_and_new_fills"]
    assert fills["historical_total"] == 2
    assert fills["since_current_generation"] == 0
    assert fills["since_resume"] is None
    assert result["有没有交易"]["since_resume"] == []


def test_binding_mismatch_fails_before_market_read():
    e = Engine(mismatch=True)
    with pytest.raises(ValueError, match="EXACT_INSTALLED_INTERNAL_CONFIG_REQUIRED"):
        overview(e, CONFIG)
    assert not any("grok_simulation_market_event" in q for q, _ in e.connection.calls)


def test_database_failure_is_not_empty_success():
    with pytest.raises(RuntimeError, match="database unavailable"):
        overview(Engine(fail=True), CONFIG)


def test_unavailable_and_market_break_do_not_claim_opportunity():
    assert "不可用" in market_explanation([], [])
    assert "休市" in market_explanation([{"status": "RECOVERING"}], [{"event_age_seconds": 500}])
    assert "不能判断" in overview(Engine(unavailable=True), CONFIG)["当前行情和门禁"]["解释"]


def test_technical_error_separate_from_scientific_defer():
    assert "技术失败" in decision_explanation([{"failure_code": "TransportClosedError"}], "DEFER")
    assert "科学判断" in decision_explanation([{"failure_code": None}], "DEFER")
    assert "不交易" in decision_explanation([], "NO_TRADE")


def test_default_output_has_no_account_economics_or_inputs():
    result = overview(Engine(), CONFIG)
    encoded = json.dumps(result)
    for forbidden in ['"cash"', '"fees"', '"realized_pnl"', '"input"', '"profile"', '"password"']:
        assert forbidden not in encoded


def test_view_accepts_a_different_exact_contract():
    result = overview(Engine(), {**CONFIG, "instrument": "SHFE.AU2612"})
    assert result["binding"]["instrument"] == "SHFE.AU2612"


def test_continuous_alias_rejected_before_connect():
    with pytest.raises(ValueError, match="CANONICAL_EXACT_INSTRUMENT_REQUIRED"):
        overview(None, {**CONFIG, "instrument": "KQ.m@SHFE.AG"})


def load_wrapper():
    import importlib.util
    from pathlib import Path

    path = next(
        parent / "scripts/arch007_installed_channel.py"
        for parent in Path(__file__).resolve().parents
        if (parent / "scripts/arch007_installed_channel.py").exists()
    )
    spec = importlib.util.spec_from_file_location("candidate_installed_channel", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_wrapper_overview_rejects_scope_and_instrument(tmp_path):
    config = {**CONFIG, "schema_version": "arch007-installed-runtime/1", "real_routing_enabled": False}
    path = tmp_path / "installed.json"
    wrapper = load_wrapper()
    path.write_text(json.dumps({**config, "decision_scope": "another-scope"}))
    with pytest.raises(ValueError, match="EXACT_INSTALLED_SIMULATION_CONFIG_REQUIRED"):
        wrapper.main(["--installed-runtime", str(path), "overview"])
    path.write_text(json.dumps({**config, "instrument": "SHFE.AU2612"}))
    with pytest.raises(ValueError, match="EXACT_INSTALLED_SIMULATION_CONFIG_REQUIRED"):
        wrapper.main(["--installed-runtime", str(path), "overview"])


def test_wrapper_old_actions_forward_unchanged(tmp_path, monkeypatch):
    path = tmp_path / "installed.json"
    path.write_text(
        json.dumps({**CONFIG, "schema_version": "arch007-installed-runtime/1", "real_routing_enabled": False})
    )
    wrapper = load_wrapper()
    received = []
    monkeypatch.setattr(wrapper, "channel_main", lambda argv: received.append(argv) or 0)
    assert wrapper.main(["--installed-runtime", str(path), "report", "--trading-date", "2026-11-09"]) == 0
    assert received[0][-3:] == ["report", "--trading-date", "2026-11-09"]
    assert received[0][received[0].index("--installed-config-version") + 1] == "current"
