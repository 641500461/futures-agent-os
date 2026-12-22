"""Full-plan input wire guidance; explicitly synthetic economics, no provider calls."""

from pathlib import Path
from typing import cast
from sqlalchemy import Engine
from datetime import UTC, datetime
from copy import deepcopy
import pytest
from futures_agent_os.agent_orchestration import arch_full_phase as candidate
from futures_agent_os.agent_orchestration.universe_authority import INSTRUMENTS

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
BASE = {"allowed_refs": ["a" * 64], "source_valid_until": "2026-12-15T10:02:00+00:00"}
POLICY = {"scope": "TEN_CONTRACT_LOCAL_SIMULATION_ONLY"}


@pytest.mark.parametrize("instrument", INSTRUMENTS)
def test_contract_scoped_to_current_ten_instruments(instrument):
    snapshot = {"instrument": instrument, "decision_scope": "main-lh-i-simulation"}
    before = deepcopy(BASE)
    result = candidate.full_plan_contract_input(BASE, snapshot, POLICY)
    contract = result["full_plan_contract"]
    assert contract["fixed_strings"]["entry_kind"] == "MARKET_WITHIN_BAND"
    assert contract["fixed_strings"]["protection_kind"] == "ABSOLUTE_PRICE"
    assert contract["fixed_strings"]["plan.action"] == "OPEN"
    assert contract["wire_conventions"]["plan.status"] == "DRAFT"
    assert contract["thesis_predicate"]["metrics"] == ["bid", "ask", "mid", "elapsed_seconds"]
    assert contract["thesis_predicate"]["operators"] == ["LT", "LTE", "GT", "GTE", "EQ"]
    assert contract["time"]["snapshot_at"] == snapshot.get("snapshot_at")
    assert "JSON null" in contract["review_response"]["intent"]
    assert "exactly" in contract["review_response"]["subject_sha256"]
    assert "every economic_intent.plan.evidence_refs" in contract["review_response"]["sources"]
    assert "never a reason for PASS" in contract["review_response"]["judgment"]
    assert contract["time"]["source_valid_until"] == BASE["source_valid_until"]
    assert BASE == before
    assert not {"entry_price", "stop_price", "quantity", "target_risk", "direction"} & contract.keys()


@pytest.mark.parametrize(
    "snapshot,policy",
    [
        ({"instrument": "UNKNOWN", "decision_scope": "main-lh-i-simulation"}, POLICY),
        ({"instrument": "DCE.LH2701", "decision_scope": "other"}, POLICY),
        ({"instrument": "DCE.LH2701", "decision_scope": "main-lh-i-simulation"}, {}),
    ],
)
def test_unrelated_profiles_unchanged(snapshot, policy):
    assert candidate.full_plan_contract_input(BASE, snapshot, policy) == BASE


def legal_intent():
    # Explicit synthetic economic fixture; never a market opportunity or model result.
    from futures_agent_os.decision import TradePlan, TradeAction, TradeDirection, ProtectionIntent
    from futures_agent_os.decision.full_trade_intent import FullTradeIntent
    from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
    from futures_agent_os.shared_kernel import EntityId, RecordedAt
    from decimal import Decimal
    from datetime import timedelta

    created = RecordedAt.from_datetime(NOW)
    expires = RecordedAt.from_datetime(NOW + timedelta(minutes=2))
    plan = TradePlan(
        EntityId.deterministic("trade_plan", "fixture"),
        EntityId.deterministic("simulation_account", "fixture"),
        "DCE.LH2701",
        "strategy:fixture",
        TradeAction.OPEN,
        TradeDirection.LONG,
        Decimal("1"),
        Decimal("100"),
        ProtectionIntent(
            Decimal("95"),
            Decimal("50"),
            intent_id=EntityId.deterministic("protection_intent", "fixture"),
            created_at=created,
        ),
        "synthetic support",
        "synthetic support failure",
        ("a" * 64,),
        "sha256:" + "a" * 64,
        expires,
        created_at=created,
    )
    return FullTradeIntent(
        plan,
        Decimal("99"),
        Decimal("101"),
        Decimal("50"),
        "",
        "pending:c",
        "pending:p",
        "pending:r",
        ThesisInvalidationSpec("bid", "LT", Decimal("95")),
    ).payload()


def economic(payload):
    import json

    return json.loads(
        json.dumps(
            {
                k: v
                for k, v in payload.items()
                if k not in {"critic_ref", "portfolio_ref", "risk_analysis_ref", "critic_plan_hash"}
            }
        )
    )


def test_legal_synthetic_wire_hydrates_without_relaxation():
    from jsonschema import validate  # type: ignore[import-untyped]
    from futures_agent_os.decision.full_trade_intent import FullTradeIntent

    payload = legal_intent()
    validate(economic(payload), candidate.intent_schema())
    assert FullTradeIntent.hydrate(payload).payload() == payload


@pytest.mark.parametrize(
    "path,value",
    [
        (("schema_version",), "1.0"),
        (("plan", "schema_version"), "arch-full-trade-intent/1"),
        (("plan", "action"), "BUY"),
        (("plan", "direction"), "BUY"),
        (("plan", "status"), "PROPOSED"),
        (("plan", "plan_id"), "trade_plan_00000000-0000-4000-8000-000000000001"),
        (("plan", "protection", "intent_id"), "protection_intent_00000000-0000-4000-8000-000000000001"),
        (("plan", "created_at"), "2026-12-15T10:00:00"),
        (("plan", "evidence_refs"), ["artifact:strategy"]),
        (("thesis_predicate", "operator"), "<"),
    ],
)
def test_free_string_schema_accepts_invalid_wire_domain_still_rejects(path, value):
    from jsonschema import validate
    from futures_agent_os.decision.full_trade_intent import FullTradeIntent

    payload = legal_intent()
    cursor = payload
    for name in path[:-1]:
        cursor = cursor[name]
    cursor[path[-1]] = value
    validate(economic(payload), candidate.intent_schema())
    with pytest.raises((ValueError, TypeError)):
        FullTradeIntent.hydrate(payload)


def test_coordinator_passes_contract_to_real_input_path(monkeypatch):
    from datetime import timedelta
    from futures_agent_os.shared_kernel import EntityId
    from types import SimpleNamespace

    account = EntityId.deterministic("simulation_account", "fixture")
    snapshot = {
        "instrument": "DCE.LH2701",
        "account_id": str(account),
        "decision_scope": "main-lh-i-simulation",
        "snapshot_at": NOW.isoformat(),
    }
    roles = {
        "market_regime": "market_state_assessment",
        "research": "evidence_synthesis",
        "strategy": "strategy_candidate",
        "pre_trade_critic": "pre_trade_critique",
        "portfolio": "portfolio_proposal",
        "risk_analyst": "risk_assessment",
    }
    proposal = {
        "candidate_ready": True,
        "snapshot_sha256": candidate.digest(snapshot),
        "research_binding": {
            "hypothesis_ref": "h",
            "strategy_ref": "strategy:fixture",
            "strategy_version": "v1",
            "scope": {"instrument": "DCE.LH2701", "decision_scope": "main-lh-i-simulation"},
            "horizon": "intraday",
        },
        "traces": {r: {"status": "COMPLETED"} for r in roles},
        "artifact_registry": {candidate.digest(r): {"ref": {"artifact_kind": kind}} for r, kind in roles.items()},
    }
    row = {
        "lease_owner": "fixture",
        "fencing_token": 1,
        "lease_expires_at": datetime.now(UTC) + timedelta(minutes=10),
        "now": datetime.now(UTC),
    }

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, *args):
            return self

        def mappings(self):
            return self

        def one(self):
            return row

    seen = []
    for offset in (0, 30):
        module = candidate
        monkeypatch.setattr(module, "_owner_facts_valid", lambda *a: True)
        monkeypatch.setattr(
            module, "PostgresExpertJournal", lambda *a: SimpleNamespace(get=lambda *a: None, put=lambda *a: None)
        )

        def invoke(profile, context, *args, **kwargs):
            seen.append(context)
            return {"status": "COMPLETED", "output": {"decision": "DEFER", "reason": "synthetic fixture; no economics"}}

        monkeypatch.setattr(module, "invoke", invoke)
        coordinator = module.FullPhaseCoordinator(
            cast(Engine, SimpleNamespace(connect=lambda: Connection())), Path("/unused"), None, POLICY
        )
        coordinator.registry = cast(
            candidate.FullPhaseRegistry,
            SimpleNamespace(resolve=lambda *a, **kw: (SimpleNamespace(timeout_seconds=60), {"fixture": "profile"})),
        )
        result = coordinator.run(
            run_id=account.value,
            snapshot=snapshot,
            candidate=proposal,
            account_id=account,
            strategy_ref="strategy:fixture",
            decision_scope="main-lh-i-simulation",
            now=datetime.now(UTC) + timedelta(seconds=offset),
        )
        assert result["reason"] == "synthetic fixture; no economics", result
    assert "full_plan_contract" in seen[0]
    assert seen[0]["full_plan_contract"]["time"]["snapshot_at"] == NOW.isoformat()
    assert candidate.digest(seen[0]) == candidate.digest(seen[1])


def test_proposal_ids_are_stable_scoped_labels_only():
    from futures_agent_os.shared_kernel import EntityId

    inputs = {**BASE, "parent_run_id": "00000000-0000-7000-8000-000000000001", "candidate_sha256": "b" * 64}
    snapshot = {"instrument": "DCE.LH2701", "decision_scope": "main-lh-i-simulation"}

    def ids(value):
        return candidate.full_plan_contract_input(value, snapshot, POLICY)["full_plan_contract"]["proposal_identity"]

    generated = ids(inputs)
    assert set(generated) == {"plan.plan_id", "plan.protection.intent_id"}
    assert EntityId.parse(generated["plan.plan_id"]).namespace == "trade_plan"
    assert EntityId.parse(generated["plan.protection.intent_id"]).namespace == "protection_intent"
    assert ids(inputs) == generated
    assert ids({**inputs, "candidate_sha256": "c" * 64}) != generated
    assert ids({**inputs, "parent_run_id": "00000000-0000-7000-8000-000000000002"}) != generated
    assert (
        "future"
        in candidate.full_plan_contract_input(inputs, snapshot, POLICY)["full_plan_contract"]["entry_semantics"]
    )


@pytest.mark.parametrize(
    "path,value",
    [
        (("plan", "version"), 2),
        (("plan", "protection", "version"), 3),
        (("thesis_predicate", "version"), 4),
        (("plan", "schema_version"), "4.2"),
        (("plan", "protection", "schema_version"), "2.0"),
        (("plan", "status"), "VALIDATED"),
    ],
)
def test_guidance_defaults_do_not_misstate_hydration_as_exact_version_one(path, value):
    from futures_agent_os.decision.full_trade_intent import FullTradeIntent

    payload = legal_intent()
    cursor = payload
    for name in path[:-1]:
        cursor = cursor[name]
    cursor[path[-1]] = value
    assert FullTradeIntent.hydrate(payload)


@pytest.mark.parametrize(
    "path", [("plan", "version"), ("plan", "protection", "version"), ("thesis_predicate", "version")]
)
@pytest.mark.parametrize("value", [0, -1])
def test_nonpositive_versions_still_rejected(path, value):
    from futures_agent_os.decision.full_trade_intent import FullTradeIntent

    payload = legal_intent()
    cursor = payload
    for name in path[:-1]:
        cursor = cursor[name]
    cursor[path[-1]] = value
    with pytest.raises(ValueError):
        FullTradeIntent.hydrate(payload)
