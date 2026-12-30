"""Offline semantic regressions; no DB/service/provider access."""

import copy
import importlib.util
import json
from pathlib import Path
import pytest

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("natural_observer", HERE / "observer.py")
o = importlib.util.module_from_spec(spec)
spec.loader.exec_module(o)
B = json.loads((HERE / "plan.json").read_text())["baseline"]


def run_fixture():
    payload = dict(
        account_id=B["account"],
        decision_scope=B["scope"],
        instrument="DCE.LH2701",
        trading_date="2026-11-13",
        session="day_am",
        calendar_source_ref="fixture:dated-source",
        calendar_sha256="fixture",
        phase_start="2026-11-13T01:00:00+00:00",
        phase_end="2026-11-13T02:15:00+00:00",
        scheduled_for="2026-11-13T01:01:25+00:00",
    )
    records = []
    for i in range(2):
        t = f"2026-11-13T01:0{i}:20+00:00"
        records.append(
            dict(
                event_time=t,
                available_time=t,
                as_of=t,
                sample_minute=f"2026-11-13T01:0{i}:00+00:00",
                bid_price="100",
                ask_price="101",
                bid_size="2",
                ask_size="3",
                source_ref="fixture:quote",
                snapshot_sha256=str(i),
                observation_sha256=str(i),
            )
        )
    snapshot = dict(payload, snapshot_at=payload["scheduled_for"], source="qualified_ram_q4_bid_ask_quotes")
    snapshot["research_quote_window"] = dict(
        schema_version="arch008-live-quote-window/1",
        is_trade_bar=False,
        requested_cutoff=snapshot["snapshot_at"],
        instrument=payload["instrument"],
        trading_date=payload["trading_date"],
        session=payload["session"],
        records=records,
    )
    binding = dict(B["strategy_binding"], scope=dict(instrument=payload["instrument"], decision_scope=B["scope"]))
    assessment = dict(binding=binding, status="DATA_SUFFICIENT", gaps=[], required_roles=B["mandatory_roles"])
    scan = dict(
        strategy_data_assessment=assessment,
        background_research_outcome={"research": {"gating": False, "status": "DEFERRED"}},
        decision="NO_TRADE",
        summary="No sufficient edge; unrelated historical research not a gate",
    )
    traces = [
        dict(task_key=role, content=dict(implementation_kind="LLM_PROVIDER", status="COMPLETED"))
        for role in ["main_select", "main_synthesize", *B["mandatory_roles"]]
    ]
    return dict(
        run_id="fixture-run",
        created_at=payload["scheduled_for"],
        updated_at=payload["scheduled_for"],
        trigger_origin="SCHEDULE",
        trigger_payload=payload,
        run_status="COMPLETED",
        claim={k: B[k] for k in ("account_id", "decision_scope", "producer_id", "config_version", "generation")},
        traces=traces,
        artifacts=[dict(kind="SNAPSHOT", content=snapshot), dict(kind="OPPORTUNITY_SCAN", content=scan)],
    )


def scan(r):
    return r["artifacts"][1]["content"]


def snapshot(r):
    return r["artifacts"][0]["content"]


def test_mature_no_trade_is_decoupled_analysis_candidate_only():
    result = o.inspect_run(run_fixture(), B)
    assert result["maturity_candidate"], result["gaps"]
    assert result["decision"] == "NO_TRADE"
    assert "NOT_ARCH008_COMPLETE" in result["interpretation"]


@pytest.mark.parametrize(
    "field,value", [("account_id", "other"), ("decision_scope", "other"), ("generation", 4), ("config_version", "old")]
)
def test_cross_scope_claims_never_count(field, value):
    r = run_fixture()
    r["claim"][field] = value
    assert not o.inspect_run(r, B)["eligible"]


def test_probe_user_and_old_phase_are_not_natural():
    for mutation in ("user", "probe", "old"):
        r = run_fixture()
        if mutation == "user":
            r["trigger_origin"] = "USER"
        elif mutation == "probe":
            r["trigger_payload"].pop("calendar_source_ref")
        else:
            r["created_at"] = "2026-11-13T02:20:00+00:00"
        assert not o.inspect_run(r, B)["eligible"]


@pytest.mark.parametrize(
    "mutation",
    [
        "one_sample",
        "stale",
        "missing",
        "false_assessment",
        "binding",
        "gating",
        "unknown_gaps",
        "duplicate",
        "cross_day",
    ],
)
def test_data_and_role_gaps_are_not_success(mutation):
    r = run_fixture()
    s = snapshot(r)
    a = scan(r)
    records = s["research_quote_window"]["records"]
    if mutation == "one_sample":
        records.pop()
    elif mutation == "stale":
        s["snapshot_at"] = s["research_quote_window"]["requested_cutoff"] = "2026-11-13T01:04:00+00:00"
    elif mutation == "missing":
        records[-1].pop("bid_size")
    elif mutation == "false_assessment":
        a.pop("strategy_data_assessment")
    elif mutation == "required_role":
        r["traces"] = [t for t in r["traces"] if t["task_key"] != "pre_trade_critic"]
    elif mutation == "binding":
        a["strategy_data_assessment"]["binding"]["strategy_version"] = "old"
    elif mutation == "gating":
        a["background_research_outcome"]["research"]["gating"] = True
    elif mutation == "unknown_gaps":
        a["strategy_data_assessment"].pop("gaps")
    elif mutation == "duplicate":
        records[1]["observation_sha256"] = records[0]["observation_sha256"]
    elif mutation == "cross_day":
        s["research_quote_window"]["trading_date"] = "2026-11-12"
    assert not o.inspect_run(r, B)["maturity_candidate"]


def test_new_short_circuit_does_not_replace_mature_model_analysis(tmp_path):
    mature = run_fixture()
    expired = copy.deepcopy(mature)
    expired["run_id"] = "later-expired"
    expired["traces"] = []
    expired["artifacts"][1]["content"] = {"failure_code": "SNAPSHOT_EXPIRED"}
    row = o.persist({"runs": [mature, expired]}, B, tmp_path)
    assert row["latest_mature_llm_analysis"]["DCE.LH2701"]["run_id"] == "fixture-run"
    assert row["short_circuit_no_llm_count"] == 1
    assert len(list((tmp_path / "runs").rglob("*.json"))) == 2
    assert json.loads(Path(row["analyses"][0]["frozen_record"]).read_text())["traces"]


@pytest.mark.parametrize(
    "code,category",
    [
        ("TransportClosedError", "PROVIDER_FAILURE"),
        ("REQUIRED_CRITIC_FAILED", "REQUIRED_REVIEW_FAILURE"),
        ("SNAPSHOT_EXPIRED", "STALE_Q4_OR_PHASE"),
        ("NO_COMPLETE_PLAN", "NO_COMPLETE_PLAN"),
        ("NEED_MORE_DATA", "DATA_GAP"),
        (None, "UNKNOWN"),
    ],
)
def test_failure_classification_is_explicit_triage(code, category):
    assert o.classify_failure(code) == category


def test_normal_fill_does_not_alarm_on_changed_economic_fingerprint():
    row = {
        "economics": [dict(initial_cash="1000", cash="1008", realized_pnl="10", fees="2")],
        "lots": [dict(lot_id="lot", quantity="1", average_price="101", stop_price="99", multiplier="10")],
        "fills": [{"fill_id": "natural-new-fill"}],
    }
    assert o.economic_findings(row) == []
    row["economics"][0]["cash"] = "1009"
    assert o.economic_findings(row) == ["CASH_CONSERVATION_DIFFERENCE:1"]
    row["lots"][0].pop("stop_price")
    assert "LOT_PARAMETERS_UNKNOWN" in o.economic_findings(row)


def test_unknown_account_is_not_zero_success():
    assert o.economic_findings({}) == ["ECONOMICS_UNKNOWN"]


def test_complete_analysis_without_candidate_reviews_is_not_execution_ready():
    r = run_fixture()
    r["traces"] = [t for t in r["traces"] if t["task_key"] in ("main_select", "strategy", "main_synthesize")]
    result = o.inspect_run(r, B)
    assert result["maturity_candidate"]
    assert result["analysis_chain_complete"]
    assert not result["candidate_review_ready"]
    assert result["candidate_review_gaps"]
    assert result["execution_readiness"] == "NOT_CERTIFIED_BY_OBSERVER"


def test_latest_actual_llm_retains_failed_newer_analysis(tmp_path):
    mature = run_fixture()
    failed = copy.deepcopy(mature)
    failed["run_id"] = "failed-newer"
    failed["traces"][0]["content"].update(status="FAILED", failure_code="PROVIDER_TIMEOUT")
    row = o.persist({"runs": [mature, failed]}, B, tmp_path)
    assert row["latest_mature_llm_analysis"]["DCE.LH2701"]["run_id"] == "fixture-run"
    assert row["latest_actual_llm"]["DCE.LH2701"]["run_id"] == "failed-newer"


class FakeResult:
    def __init__(self, values):
        self.values = values

    def mappings(self):
        return self.values


class FakeConnection:
    def __init__(self, defect=None):
        self.statements = []
        self.defect = defect
        self.rolled_back = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        sql = str(sql)
        self.statements.append((sql, params))
        if "transaction_timestamp() observed_at" in sql:
            data = dict(
                observed_at="2026-11-12T10:30:00+00:00",
                read_only="on",
                isolation="repeatable read",
                database=B["database"],
            )
            if self.defect == "readonly":
                data["read_only"] = "off"
            return FakeResult([data])
        if "FROM fao.arch_producer_binding" in sql:
            data = {k: B[k] for k in ("producer_id", "generation", "config_version")}
            data["state"] = "ACTIVE"
            if self.defect == "producer":
                data["generation"] = 4
            return FakeResult([data])
        if "FROM fao.autonomy_mode_binding" in sql:
            return FakeResult(
                [dict(version=2 if self.defect == "mode" else B["binding_version"], run_versions_sha256=B["bundle"])]
            )
        if "FROM fao.grok_simulation_account" in sql:
            return FakeResult([dict(initial_cash=1000, cash=1000, realized_pnl=0, fees=0)])
        return FakeResult([])

    def rollback(self):
        self.rolled_back = True


class FakeEngine:
    def __init__(self, connection):
        self.connection = connection

    def connect(self):
        return self.connection


def test_sampling_is_readonly_rr_and_scoped_without_zero_failure_coercion():
    c = FakeConnection()
    row = o.sample(FakeEngine(c), B, o.stamp("2026-11-12T10:23:00+00:00"))
    assert c.statements[0][0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
    assert all(sql.startswith("SELECT") for sql, params in c.statements[1:])
    assert c.rolled_back
    assert row["economic_findings"] == []
    run_sql = next(sql for sql, params in c.statements if "ORDER BY r.created_at LIMIT 2001" in sql)
    assert all(
        s in run_sql
        for s in (
            ":since",
            ":account",
            ":scope",
            ":producer_id",
            ":config_version",
            ":generation",
            "DCE.LH2701",
            "DCE.I2701",
        )
    )
    assert "statement_timeout=10000" in o.OPTIONS
    assert "default_transaction_read_only=on" in o.OPTIONS


@pytest.mark.parametrize("defect", ["readonly", "producer", "mode"])
def test_sampling_pin_or_readonly_mismatch_is_not_success(defect):
    with pytest.raises(ValueError):
        o.sample(FakeEngine(FakeConnection(defect)), B, o.stamp("2026-11-12T10:23:00+00:00"))
