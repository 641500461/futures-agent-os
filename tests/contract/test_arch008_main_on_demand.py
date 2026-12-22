"""Synthetic adapter contracts only: no live DB, model or external messages."""

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from futures_agent_os.adapters.codex_app_server import LocalProviderDeadlineExceeded
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, prompt, schema
from futures_agent_os.channel_gateway import main_on_demand as module
from test_arch_003_experts import Transport

READ_FACTS = module.InstalledMainResearchAdapter._facts

NOW = datetime(2026, 11, 19, 2, tzinfo=UTC)
ACCOUNT = "simulation_account_12345678-1234-1234-1234-123456789abc"


@pytest.fixture
def fixture(monkeypatch):
    config = {
        "schema_version": "arch007-installed-runtime/2",
        "real_routing_enabled": False,
        "account_id": ACCOUNT,
        "decision_scope": "main-test",
        "strategy_ref": "strategy:test",
        "config_version": "config:current",
        "instrument": "DCE.LH2701",
        "instruments": ["DCE.LH2701", "DCE.I2701"],
        "expert_registry": "/fixture/experts.json",
        "full_phase_registry": "/fixture/full.json",
        "execution_policy": "/fixture/policy.json",
        "qualified_run_versions": ["qualified"],
    }
    snapshot = {
        "account_id": ACCOUNT,
        "decision_scope": "main-test",
        "instrument": "DCE.LH2701",
        "snapshot_at": (NOW - timedelta(hours=3)).isoformat(),
        "purpose": "RESEARCH",
    }
    facts = {
        "source": {
            "run_id": "run:actual-frozen",
            "original_producer_claim": {"generation": 11, "config_version": "config:current"},
            "selection": "CURRENT_INSTALLED_GENERATION",
            "recorded_at": (NOW - timedelta(hours=3)).isoformat(),
            "content_sha256": "a" * 64,
            "frozen_input": {
                "snapshot": snapshot,
                "allowed_refs": ["snapshot:actual"],
                "learning_inputs": [],
                "selected_research_binding": None,
            },
        },
        "current": {
            "observed_at": NOW.isoformat(),
            "cash": "100000",
            "generation": 11,
            "contract_counts": [{"instrument": "DCE.LH2701", "open_lots": 0, "working_orders": 0}],
            "live_ram_observed": False,
            "execution_authority": False,
        },
    }
    profile = ExpertProfile(
        "main_synthesize",
        "installed-main",
        7,
        "gpt-6.1-sol",
        "low",
        "/bin/echo",
        timeout_seconds=150,
        max_tokens=50_000,
    )
    payload = profile.payload()
    monkeypatch.setattr(module, "runtime_versions", lambda *args: "qualified")
    monkeypatch.setattr(module.ExpertRegistry, "resolve", lambda *args: (profile, {"profile": payload}))
    monkeypatch.setattr(module.InstalledMainResearchAdapter, "_facts", lambda *args: copy.deepcopy(facts))
    transport = Transport(candidate=False, change={"main_synthesize": {"summary": "现有资料不足以支持新结论。"}})
    adapter = module.InstalledMainResearchAdapter(None, config, transport=transport)
    return adapter, transport, facts, config, payload


def test_one_new_call_exact_qualified_prompt_schema_and_empty_tools(fixture):
    adapter, fake, facts, config, payload = fixture
    calls = []

    def transport(request):
        calls.append(request)
        return fake(request)

    adapter.transport = transport
    reply = adapter.reanalyze("请重新分析现在为什么没有交易？", now=NOW)
    assert reply.state == "COMPLETED"
    assert fake.calls == ["main_synthesize"]
    request = calls[0]
    assert request["instructions"] == prompt("main_synthesize", 7)
    assert request["output_schema"] == schema("main_synthesize")
    assert request["tools"] == ()
    assert request["expected_provider_environment"] == payload["provider_environment"]
    assert 0 < request["timeout_seconds"] <= 60
    context = json.loads(request["input"])
    assert context["snapshot"] == facts["source"]["frozen_input"]["snapshot"]
    assert context["operator_research_task"]["current_sql_facts"]["cash"] == "100000"
    assert "原行情资料截至2026-11-18T23:00:00+00:00" in reply.text
    assert "未观测当前RAM行情" in reply.text
    assert "main-trace:run:actual-frozen:" in reply.text
    assert reply.trace["on_demand_research_only"] is True
    assert "operator_research_task" not in facts["source"]["frozen_input"]


@pytest.mark.parametrize("question", ["", " ", "x" * 1001, "bad\x00", None])
def test_invalid_question_never_calls(fixture, question):
    adapter, fake, *_ = fixture
    assert adapter.reanalyze(question, now=NOW).state == "INVALID_QUESTION"
    assert not fake.calls


def test_uninstalled_scope_and_changed_qualification_never_call(fixture, monkeypatch):
    adapter, fake, *_ = fixture
    assert adapter.reanalyze("重新分析", now=NOW, instrument="DCE.M2701").state == "SOURCE_UNAVAILABLE"
    monkeypatch.setattr(module, "runtime_versions", lambda *args: "changed")
    assert adapter.reanalyze("重新分析", now=NOW).state == "QUALIFICATION_UNAVAILABLE"
    assert not fake.calls


@pytest.mark.parametrize(
    "field,value",
    [
        ("account_id", "other"),
        ("decision_scope", "other"),
        ("instrument", "DCE.I2701"),
        ("snapshot_at", "2026-11-20T00:00:00+00:00"),
    ],
)
def test_wrong_or_future_frozen_scope_never_calls(fixture, field, value):
    adapter, fake, facts, *_ = fixture
    facts["source"]["frozen_input"]["snapshot"][field] = value
    assert adapter.reanalyze("重新分析", now=NOW).state == "SOURCE_UNAVAILABLE"
    assert not fake.calls


@pytest.mark.parametrize(
    "change,state",
    [
        ({"evidence_refs": ["invented"]}, "PROVIDER_FAILED"),
        ({"summary": "中文```code```"}, "UNUSABLE_RESPONSE"),
    ],
)
def test_invalid_or_nonresearch_outputs_fail_closed(fixture, change, state):
    adapter, fake, *_ = fixture
    fake.change["main_synthesize"].update(change)
    reply = adapter.reanalyze("重新分析", now=NOW)
    assert reply.state == state
    assert fake.calls == ["main_synthesize"]
    assert not reply.evidence_refs


def test_readonly_projection_displays_only_qualified_summary(fixture):
    adapter, fake, *_ = fixture
    fake.change["main_synthesize"].update(summary="English only", roles=["research"])
    reply = adapter.reanalyze("重新分析", now=NOW)
    assert reply.state == "COMPLETED"
    assert "English only" in reply.text
    assert "roles" not in reply.text
    assert fake.calls == ["main_synthesize"]


def test_local_timeout_has_one_attempt_and_no_new_conclusion(fixture):
    adapter, _, *_ = fixture
    calls = []

    def fail(request):
        calls.append(request)
        raise LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")

    adapter.transport = fail
    reply = adapter.reanalyze("重新分析", now=NOW)
    assert reply.state == "DEADLINE_EXCEEDED"
    assert len(calls) == 1
    assert "新结论" in reply.text


def test_source_or_qualification_errors_do_not_leak_exception_secrets(fixture, monkeypatch):
    adapter, fake, *_ = fixture

    def fail(*args):
        raise RuntimeError("secret-must-not-appear")

    monkeypatch.setattr(adapter, "_facts", fail)
    reply = adapter.reanalyze("重新分析", now=NOW)
    assert reply.state == "SOURCE_UNAVAILABLE"
    assert "secret" not in reply.text
    assert not fake.calls


def test_caller_cannot_substitute_an_uninstalled_registry(fixture):
    _, _, _, config, _ = fixture
    with pytest.raises(ValueError, match="INSTALLED_EXPERT_REGISTRY_REQUIRED"):
        module.InstalledMainResearchAdapter(None, config, Path("/different/experts.json"))


def test_sql_snapshot_is_read_only_bounded_and_exact_generation(fixture):
    adapter, _, facts, *_ = fixture
    statements = []
    params = []

    class Result:
        def __init__(self, value):
            self.value = value

        def mappings(self):
            return self.value

    class Connection:
        def execution_options(self, **options):
            assert options == {"isolation_level": "REPEATABLE READ"}
            return self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def begin(self):
            return self

        def execute(self, query, values=None):
            sql = str(query)
            statements.append(sql)
            params.append(copy.deepcopy(values))
            if "FROM fao.arch_producer_binding b" in sql:
                return Result([dict(facts["current"])])
            if "FROM agent_shadow.expert_trace t" in sql:
                return Result([copy.deepcopy(facts["source"])])
            if "AS open_lots" in sql:
                return Result([{"instrument": values["instrument"], "open_lots": 0, "working_orders": 0}])
            return Result([])

    class Engine:
        def connect(self):
            return Connection()

    adapter.engine = Engine()
    result = READ_FACTS(adapter, "DCE.LH2701")
    assert statements[:2] == ["SET TRANSACTION READ ONLY", "SET LOCAL statement_timeout = '8s'"]
    assert all(sql.startswith(("SELECT", "SET")) for sql in statements)
    query = next(sql for sql in statements if "FROM agent_shadow.expert_trace t" in sql)
    assert "pc.content->'producer_claim'->>'generation'=CAST(:generation AS text)" in query
    assert "pc.content->'producer_claim'->>'config_version'=:config" in query
    assert "r.trigger_payload->>'decision_scope'=:scope" in query
    assert "octet_length" in query and "LIMIT 1" in query
    assert params[3]["generation"] == 11
    assert result["current"]["live_ram_observed"] is False
    assert len(result["current"]["contract_counts"]) == 2
    assert "stop_token" not in canonical_text(result)


def canonical_text(value):
    return json.dumps(value, sort_keys=True)


def test_sql_observation_after_call_start_is_not_rejected(fixture):
    adapter, fake, *_ = fixture
    reply = adapter.reanalyze("请重新分析", now=NOW - timedelta(milliseconds=20))
    assert reply.state == "COMPLETED"
    assert fake.calls == ["main_synthesize"]


def test_historical_fallback_is_explicit_and_still_uses_current_profile(fixture):
    adapter, fake, facts, *_ = fixture
    facts["source"]["selection"] = "HISTORICAL_SAME_SCOPE_EXACT_CONTRACT"
    facts["source"]["original_producer_claim"] = {"generation": 9, "config_version": "old-config"}
    reply = adapter.reanalyze("根据资料重新分析", now=NOW)
    assert reply.state == "COMPLETED"
    assert "原分析代次：9" in reply.text
    assert "历史同账户、同范围及同合约资料" in reply.text
    task = fake.inputs["main_synthesize"]["operator_research_task"]
    assert task["original_producer_claim"]["config_version"] == "old-config"
    assert reply.trace["profile"]["config"]["profile_id"] == "installed-main"


def test_new_bar_publication_is_separate_from_original_frozen_snapshot(fixture):
    adapter, fake, facts, *_ = fixture
    facts["current"]["published_research_bars"] = [
        {
            "research_bar_source_refs": ["research-bar:new-native"],
            "research_bars": [{"source_ref": "research-bar:new-native"}],
            "research_bar_execution_authority": False,
            "research_bar_coverage": {"cutoff": NOW.isoformat(), "market_freshness_evaluated": False},
        }
    ]
    reply = adapter.reanalyze("重新分析分钟资料", now=NOW)
    assert reply.state == "COMPLETED"
    context = fake.inputs["main_synthesize"]
    assert "research-bar:new-native" in context["allowed_refs"]
    assert "published_research_bars" not in context["snapshot"]
    assert "不证明当前行情新鲜" in reply.text
