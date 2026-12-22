"""The deterministic proposal survives both review stages and durable recovery.

Only synthetic fixtures in a scratch ARCH-007 database, never an order or a provider.
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import runpy

import pytest

from futures_agent_os.agent_orchestration.full_plan_reviews import verify_stored_plan_reviews
from futures_agent_os.agent_orchestration.bar_candidate import BREAKOUT, PULLBACK
from futures_agent_os.agent_orchestration.universe_authority import INSTRUMENTS
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.shared_kernel import RecordedAt

URL = os.getenv("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif("arch007" not in URL, reason="requires disposable ARCH-007 PostgreSQL")
HERE = Path(__file__).resolve().parent


def prepared(tmp_path, monkeypatch, instrument, short=False, mutation=None, prepare_source=None):
    monkeypatch.syspath_prepend(str(HERE.parent / "contract"))
    from test_bar_review import bar_graph
    from test_arch_003_experts import MemoryJournal

    fixture = runpy.run_path(str(HERE / "test_arch_007_full_phase_postgresql.py"))
    engine, full, transport, args = fixture["setup"](tmp_path, mutation)
    folder = tmp_path / "experts"
    folder.mkdir()
    expert, s, now, t = bar_graph(folder, instrument, arm=BREAKOUT if short else PULLBACK, short=short)
    account = str(args["account_id"])
    s["account_id"] = account
    for key in ("portfolio_facts", "risk_facts"):
        s[key]["account_id"] = account
    if prepare_source is not None:
        prepare_source(expert, s, now)
    registry = json.loads(expert.registry.path.read_text())
    registry["activation"]["account_id"] = account
    expert.registry.path.write_text(json.dumps(registry))
    candidate = expert.run(s, now, MemoryJournal(), str(args["run_id"]))
    assert candidate["candidate_ready"], candidate.get("summary")
    assert "strategy" not in t.calls and "main_select" not in t.calls
    binding = candidate["research_binding"]
    reg = json.loads(full.registry.path.read_text())
    reg["activation"].update(decision_scope=s["decision_scope"], strategy_ref=binding["strategy_ref"])
    full.registry.path.write_text(json.dumps(reg))
    full.execution_policy = expert.execution_policy
    args.update(
        snapshot=s,
        candidate=candidate,
        now=now,
        decision_scope=s["decision_scope"],
        strategy_ref=binding["strategy_ref"],
    )
    return engine, full, transport, args


@pytest.mark.parametrize("index,instrument", list(enumerate(INSTRUMENTS)))
def test_full_intent_is_derived_only_and_survives_recovery(tmp_path, monkeypatch, index, instrument):
    short = bool(index % 2)
    engine, full, transport, args = prepared(tmp_path, monkeypatch, instrument, short)
    contexts = []

    def observe(request):
        ctx = json.loads(request["input"])
        assert "PRIVATE_SENTINEL" not in request["input"]
        assert "trigger" not in ctx["triggered_entry"]
        assert ctx["triggered_entry"]["can_change_economics"] is False
        assert ctx["triggered_entry"]["historical_evidence"]["instrument"] == instrument
        assert "bar_candidate_review" not in request["input"]
        assert "strategy_data_contracts" not in request["input"]
        assert ctx["candidate"]["execution_policy"]["execution_authority"] is False
        assert ctx["economic_intent"]["plan"]["instrument"] == instrument
        assert "quote_records" not in ctx["snapshot"]
        contexts.append(ctx)
        return transport(request)

    full.transport = observe
    try:
        signal = args["candidate"]["deterministic_entry"]["candidate"]
        result = full.run(**args)
        assert result["decision"] == "FULL_PLAN", result
        assert len(contexts) == 4 and len({x["subject_sha256"] for x in contexts}) == 1
        assert sorted(transport.calls) == ["main_plan", "portfolio", "pre_trade_critic", "risk"]
        intent = FullTradeIntent.hydrate(result["intent"])
        assert all(x["subject_sha256"] == intent.review_subject for x in contexts)
        assert intent.plan.direction.value == signal["direction"]
        assert intent.plan.entry_price == Decimal(signal["entry_lower" if short else "entry_upper"])
        assert intent.entry_lower == Decimal(signal["entry_lower"]) and intent.entry_upper == Decimal(
            signal["entry_upper"]
        )
        assert intent.plan.quantity == 1
        assert intent.plan.protection.stop_price == intent.thesis_predicate.threshold == Decimal(signal["stop"])
        assert intent.thesis_predicate.metric == ("ask" if short else "bid")
        assert intent.plan.protection.take_profit_price == Decimal(signal["target"])
        assert intent.plan.expires_at.value == datetime.fromisoformat(signal["expires_at"])
        assert intent.plan.protection.time_limit_at.value == datetime.fromisoformat(signal["exit_deadline"])
        assert (
            intent.plan.protection.max_loss == intent.target_risk == Decimal(signal["estimated_stressed_stop_loss_cny"])
        )
        with engine.connect() as con:
            assert verify_stored_plan_reviews(con, intent, RecordedAt.from_datetime(datetime.now(UTC)))
        assert full.run(**args) == result and len(transport.calls) == 4
    finally:
        engine.dispose()


@pytest.mark.parametrize("mutation", ["review", "subject"])
def test_any_failed_review_or_changed_subject_blocks_intent(tmp_path, monkeypatch, mutation):
    engine, full, t, args = prepared(tmp_path, monkeypatch, "DCE.LH2701", mutation=mutation)
    try:
        result = full.run(**args)
        assert result["decision"] == "DEFER" and result["intent"] is None
        assert t.calls and "strategy_plan" not in t.calls
        if mutation == "review":
            assert "main_plan" not in t.calls
    finally:
        engine.dispose()


def test_cannot_reconstruct_a_different_signal_or_use_expired_source(tmp_path, monkeypatch):
    engine, full, t, args = prepared(tmp_path, monkeypatch, "SHFE.CU2701")
    try:
        for key in (
            "direction",
            "stop",
            "target",
            "quantity",
            "strategy",
            "entry_lower",
            "expires_at",
            "estimated_stressed_stop_loss_cny",
        ):
            other = deepcopy(args["candidate"])
            other["deterministic_entry"]["candidate"][key] = "changed"
            assert full.run(**{**args, "candidate": other})["decision"] == "DEFER"
        for key in ("strategy_data_policy_sha256", "deterministic_entry"):
            other = deepcopy(args["candidate"])
            del other[key]
            assert full.run(**{**args, "candidate": other})["decision"] == "DEFER"
        other = deepcopy(args["candidate"])
        other["traces"]["strategy"]["implementation_kind"] = "MODEL"
        assert full.run(**{**args, "candidate": other})["decision"] == "DEFER"
        expired = full.run(**{**args, "now": args["now"] + timedelta(seconds=300)})
        assert expired["decision"] == "DEFER"
        assert not t.calls
    finally:
        engine.dispose()
