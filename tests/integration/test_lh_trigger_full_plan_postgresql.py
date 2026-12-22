"""Fresh synthetic LH triggers through both model review stages and durable checkpoints."""

from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import runpy

import pytest

from futures_agent_os.agent_orchestration.arch_shadow import digest

URL = os.environ.get("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif("arch007" not in URL, reason="requires disposable ARCH-007 PostgreSQL")
HERE = Path(__file__).resolve().parent


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_trigger_survives_complete_review_and_checkpoint(tmp_path, monkeypatch, side):
    monkeypatch.syspath_prepend(str(HERE.parent / "contract"))
    from test_arch008_lh_deterministic_entry import fixture
    from test_arch_003_experts import MemoryJournal

    old = runpy.run_path(str(HERE / "test_arch_007_full_phase_postgresql.py"))
    engine, full, transport, args = old["setup"](tmp_path)
    expert_dir = tmp_path / "experts"
    expert_dir.mkdir()
    expert, snapshot, now, _, _ = fixture(expert_dir, direction=side)
    account = str(args["account_id"])
    snapshot["account_id"] = account
    for key in ("portfolio_facts", "risk_facts"):
        snapshot[key].update(account_id=account, decision_scope=snapshot["decision_scope"])
    registry = json.loads(expert.registry.path.read_text())
    registry["activation"].update(account_id=account, decision_scope=snapshot["decision_scope"])
    expert.registry.path.write_text(json.dumps(registry))
    candidate = expert.run(snapshot, now, MemoryJournal(), str(args["run_id"]))
    assert candidate["candidate_ready"], (
        candidate.get("failure_code"),
        candidate.get("fan_in"),
        candidate.get("summary"),
    )
    signal = candidate["deterministic_entry"]["candidate"]
    binding = candidate["research_binding"]
    registry = json.loads(full.registry.path.read_text())
    registry["activation"].update(decision_scope=snapshot["decision_scope"], strategy_ref=binding["strategy_ref"])
    full.registry.path.write_text(json.dumps(registry))
    full.execution_policy = expert.execution_policy
    plan = transport.intent["plan"]
    price = signal["entry_upper"] if side == "LONG" else signal["entry_lower"]
    plan.update(
        instrument=snapshot["instrument"],
        strategy_ref=binding["strategy_ref"],
        direction=side,
        entry_price=price,
        evidence_refs=[digest(candidate)],
        snapshot_ref="sha256:" + digest(snapshot),
        expires_at=signal["expires_at"],
    )
    risk = str(Decimal(signal["estimated_stressed_stop_loss_cny"]))
    plan["protection"].update(
        stop_price=signal["stop"],
        take_profit_price=signal["target"],
        max_loss=risk,
        time_limit_at=signal["exit_deadline"],
    )
    transport.intent.update(entry_lower=signal["entry_lower"], entry_upper=signal["entry_upper"], target_risk=risk)
    transport.intent["thesis_predicate"] = dict(
        metric="bid" if side == "LONG" else "ask",
        operator="LT" if side == "LONG" else "GT",
        threshold=signal["stop"],
        version=1,
    )
    args.update(
        snapshot=snapshot,
        candidate=candidate,
        now=now,
        decision_scope=snapshot["decision_scope"],
        strategy_ref=binding["strategy_ref"],
    )

    def provider(request):
        context = json.loads(request["input"])
        assert context["triggered_entry"] == signal
        return transport(request)

    full.transport = provider
    try:
        for key, bad in (("stop", "1"), ("direction", "WRONG")):
            original = signal[key]
            signal[key] = bad
            assert full.run(**args)["reason"] == "LH_TRIGGERED_ENTRY_REQUIRED"
            signal[key] = original
        assert not transport.calls
        result = full.run(**args)
        assert result["decision"] == "FULL_PLAN", result
        assert result["intent"]["plan"]["direction"] == side
        assert datetime.fromisoformat(result["intent"]["plan"]["expires_at"]) <= datetime.fromisoformat(
            signal["expires_at"]
        )
        assert set(transport.calls) == {"strategy_plan", "pre_trade_critic", "portfolio", "risk", "main_plan"}
        assert full.run(**args) == result
        assert len(transport.calls) == 5
    finally:
        engine.dispose()
