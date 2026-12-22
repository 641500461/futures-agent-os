"""Expanded-market derived model views also bind the durable full-plan review."""

from datetime import timedelta
import json
import os
from pathlib import Path
import runpy

import pytest

from futures_agent_os.agent_orchestration.arch_shadow import digest

URL = os.environ.get("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif("arch007" not in URL, reason="requires disposable ARCH-007 PostgreSQL")
HERE = Path(__file__).resolve().parent


@pytest.mark.parametrize("instrument", ["CZCE.CF701", "DCE.PP2701", "SHFE.FU2701"])
def test_expanded_market_full_review_uses_derived_facts(tmp_path, monkeypatch, instrument):
    monkeypatch.syspath_prepend(str(HERE.parent / "contract"))
    from test_ten_simulation_strategy import configured_graph
    from test_arch_003_experts import MemoryJournal, Transport

    fixtures = runpy.run_path(str(HERE / "test_arch_007_full_phase_postgresql.py"))
    engine, full, transport, args = fixtures["setup"](tmp_path)
    try:
        expert_dir = tmp_path / "experts"
        expert_dir.mkdir()
        expert, snapshot, now, binding = configured_graph(expert_dir, instrument, Transport())
        account = str(args["account_id"])
        snapshot["account_id"] = account
        for key in ("portfolio_facts", "risk_facts"):
            snapshot[key]["account_id"] = account
        registry = json.loads(expert.registry.path.read_text())
        registry["activation"]["account_id"] = account
        expert.registry.path.write_text(json.dumps(registry))
        candidate = expert.run(snapshot, now, MemoryJournal(), str(args["run_id"]))
        assert candidate["candidate_ready"], candidate.get("failure_code")
        registry = json.loads(full.registry.path.read_text())
        registry["activation"].update(decision_scope=snapshot["decision_scope"], strategy_ref=binding["strategy_ref"])
        full.registry.path.write_text(json.dumps(registry))
        full.execution_policy = expert.execution_policy
        transport.intent["plan"].update(
            instrument=instrument,
            strategy_ref=binding["strategy_ref"],
            evidence_refs=[digest(candidate)],
            snapshot_ref="sha256:" + digest(snapshot),
            expires_at=(now + timedelta(minutes=4)).isoformat(),
        )
        args.update(
            snapshot=snapshot,
            candidate=candidate,
            now=now,
            decision_scope=snapshot["decision_scope"],
            strategy_ref=binding["strategy_ref"],
        )

        def provider(request):
            model_input = json.loads(request["input"])
            assert model_input["snapshot"]["local_market_summary"]["reference_price_region"] == ["9120", "9130"]
            assert model_input["snapshot"]["review_facts"]["execution_authority"] is False
            assert model_input["snapshot"]["window_evidence"]["execution_authority"] is False
            contract = model_input["full_plan_contract"]
            assert contract["fixed_strings"]["entry_kind"] == "MARKET_WITHIN_BAND"
            assert contract["time"]["snapshot_at"] == snapshot["snapshot_at"]
            assert "private_sentinel" not in json.dumps(model_input)
            return transport(request)

        full.transport = provider
        outcome = full.run(**args)
        assert outcome["decision"] == "FULL_PLAN", outcome
        assert outcome["intent"]["plan"]["instrument"] == instrument
        assert len(transport.calls) == 5
        assert full.run(**{**args, "now": now + timedelta(seconds=1)}) == outcome
        assert len(transport.calls) == 5
    finally:
        engine.dispose()
