"""Actual PostgreSQL append-only ten-contract authority; dedicated DB only."""

from datetime import datetime, UTC, timedelta
from decimal import Decimal
import json
import os
from uuid import uuid4
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.agent_orchestration.universe_authority import INSTRUMENTS, CUTOFF, append_authorized_universe
from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff
from futures_agent_os.decision import (
    ApprovalAction,
    AutonomyMode,
    AutonomyModeBinding,
    BindingStatus,
    MandateScope,
    MandateStatus,
    SimulationAutonomyMandate,
)
from futures_agent_os.decision.producer_fence import transition
from futures_agent_os.shared_kernel import EntityId, RecordedAt

URL = os.environ.get("UNIVERSE_AUTHORITY_TEST_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="dedicated UNIVERSE_AUTHORITY_TEST_URL required")


@pytest.fixture
def authority():
    parsed = make_url(URL)
    assert parsed.database == "fao_arch004_shadow_universe_release_20261209" and parsed.query.get("host") == "/tmp"
    e = create_engine(URL, hide_parameters=True)
    now = datetime.now(UTC)
    created = now - timedelta(minutes=1)
    until = datetime.fromisoformat(CUTOFF)
    account = EntityId.new("simulation_account")
    mid = EntityId.new("mandate")
    bid = EntityId.new("mode_binding")
    scope = MandateScope(
        account,
        ("DCE.I2701", "DCE.LH2701"),
        ("grok-bot-discretionary-v1",),
        ("provider-day-1", "provider-day-2", "provider-day-3", "provider-observed-night-1"),
        frozenset({ApprovalAction.OPEN}),
        Decimal("1"),
        "risk://unchanged",
        "notify://unchanged",
        "escalate://unchanged",
    )
    mandate = SimulationAutonomyMandate(
        mid,
        1,
        MandateStatus.ACTIVE,
        scope,
        RecordedAt.from_datetime(until),
        RecordedAt.from_datetime(created),
        "user:fixture",
    )
    mode = AutonomyModeBinding(
        bid,
        14,
        AutonomyMode.AUTONOMOUS_SIMULATION,
        BindingStatus.ACTIVE,
        account,
        mid,
        1,
        "a" * 64,
        RecordedAt.from_datetime(until),
        RecordedAt.from_datetime(created),
        scope.sha256,
        "scan://unchanged",
        "universe://old",
        "qualification://old",
        "FIXTURE_INITIAL",
        "user:fixture",
        "evidence://fixture",
    )
    snapshot = {
        "account_id": str(account.value),
        "instruments": list(scope.instruments),
        "strategies": list(scope.strategies),
        "sessions": list(scope.sessions),
        "actions": ["OPEN"],
        "quantity_ceiling": "1",
    }
    with e.begin() as c:
        for table in [
            "agent_shadow.artifact",
            "agent_shadow.expert_trace",
            "agent_checkpoint.v3_autonomy_workflow_run",
            "fao.arch_legacy_work_transfer",
            "fao.arch_producer_history",
            "fao.arch_producer_strategy",
            "fao.arch_producer_binding",
            "fao.autonomy_mode_binding",
            "fao.simulation_autonomy_mandate",
            "fao.grok_operator_command",
            "fao.grok_operator_control",
            "fao.grok_simulation_account",
            "fao.grok_simulation_service",
            "fao.grok_simulation_outage",
        ]:
            c.execute(text("TRUNCATE " + table + " CASCADE"))
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        PersistentSimulation().initialize(c, account, RecordedAt.from_datetime(created))
        c.execute(
            text(
                "INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id,stop_token,stop_requested_at) VALUES(TRUE,TRUE,:now,'fixture-owned-pause',:token,:now)"
            ),
            {"now": created, "token": uuid4()},
        )
        c.execute(
            text(
                "INSERT INTO fao.simulation_autonomy_mandate(mandate_id,version,status,simulation_account_id,environment,scope,scope_sha256,risk_policy_ref,notification_policy_ref,escalation_policy_ref,expires_at,recorded_by,authority_sha256,created_at) VALUES(:id,1,'ACTIVE',:account,'sim_prod',CAST(:scope AS jsonb),:sha,'risk://unchanged','notify://unchanged','escalate://unchanged',:until,'user:fixture',:hash,:created)"
            ),
            {
                "id": mid.value,
                "account": account.value,
                "scope": json.dumps(snapshot),
                "sha": scope.sha256,
                "until": until,
                "hash": mandate.authorization_hash,
                "created": created,
            },
        )
        c.execute(
            text(
                "INSERT INTO fao.autonomy_mode_binding(binding_id,version,mode,binding_status,account_id,mandate_id,mandate_version,run_versions_sha256,binding_sha256,scope_snapshot,scope_sha256,qualified_artifact_ref,expires_at,recorded_at,scan_policy_ref,universe_policy_ref,transition_reason,transition_actor,evidence_ref) VALUES(:id,14,'AUTONOMOUS_SIMULATION','ACTIVE',:account,:mandate,1,:bundle,:hash,CAST(:scope AS jsonb),:sha,'qualification://old',:until,:created,'scan://unchanged','universe://old','FIXTURE_INITIAL','user:fixture','evidence://fixture')"
            ),
            {
                "id": bid.value,
                "account": account.value,
                "mandate": mid.value,
                "bundle": "a" * 64,
                "hash": mode.binding_hash,
                "scope": json.dumps(snapshot),
                "sha": scope.sha256,
                "until": until,
                "created": created,
            },
        )
        for gen in range(27):
            transition(
                c,
                account_id=account.value,
                decision_scope="main-lh-i-simulation",
                strategies=scope.strategies,
                expected_generation=gen,
                producer_id="internal-main",
                config_version="old-config",
                state="ACTIVE",
                evidence_ref="test-only:old",
            )
    cfg = {
        "account_id": str(account),
        "decision_scope": "main-lh-i-simulation",
        "strategy_ref": "grok-bot-discretionary-v1",
        "instrument": "DCE.LH2701",
        "instruments": ["DCE.LH2701", "DCE.I2701"],
        "real_routing_enabled": False,
        "mandate_id": str(mid.value),
        "mandate_version": 1,
        "binding_id": str(bid.value),
        "binding_version": 14,
        "qualified_run_versions": ["a" * 64],
        "config_version": "old-config",
    }
    new = {
        **cfg,
        "instruments": list(INSTRUMENTS),
        "mandate_version": 2,
        "binding_version": 15,
        "qualified_run_versions": ["b" * 64],
        "config_version": "new-config",
    }
    yield e, cfg, new, now
    e.dispose()


def read(e):
    with e.connect() as c:
        economics = {
            name: c.execute(
                text(
                    f"SELECT md5(coalesce(string_agg(row_to_json(t)::text,E'\\n' ORDER BY row_to_json(t)::text),'')) FROM fao.grok_simulation_{name} t"
                )
            ).scalar_one()
            for name in ["account", "order", "fill", "lot", "ledger"]
        }
        return {
            "mandates": [
                dict(r)
                for r in c.execute(text("SELECT * FROM fao.simulation_autonomy_mandate ORDER BY version")).mappings()
            ],
            "modes": [
                dict(r) for r in c.execute(text("SELECT * FROM fao.autonomy_mode_binding ORDER BY version")).mappings()
            ],
            "producer": dict(
                c.execute(text("SELECT generation,state,config_version FROM fao.arch_producer_binding"))
                .mappings()
                .one()
            ),
            "economics": economics,
        }


def apply(e, cfg, new, now):
    with e.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        return append_authorized_universe(
            c,
            cfg,
            new,
            expected_generation=27,
            now=now,
            qualification_ref="qualification://reviewed-ten",
            evidence_ref="evidence://explicit-user-ten",
        )


def test_typed_authority_append_and_ten_key_admission(authority):
    e, cfg, new, now = authority
    before = read(e)
    apply(e, cfg, new, now)
    after = read(e)
    assert after["mandates"][0] == before["mandates"][0] and after["modes"][0] == before["modes"][0]
    assert after["economics"] == before["economics"]
    assert after["producer"] == {"generation": 28, "state": "PAUSED_NEW_OPEN", "config_version": "new-config"}
    assert [r["version"] for r in after["mandates"]] == [1, 2] and [r["version"] for r in after["modes"]] == [14, 15]
    for key in ["expires_at", "risk_policy_ref", "notification_policy_ref", "escalation_policy_ref"]:
        assert after["mandates"][1][key] == before["mandates"][0][key]
    assert after["mandates"][1]["scope"]["sessions"] == before["mandates"][0]["scope"]["sessions"]
    assert after["mandates"][1]["scope"]["quantity_ceiling"] == "1"
    with e.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert authority_cutoff(c, new, datetime.fromisoformat(CUTOFF), now, "b" * 64)["mandate_version"] == 2
    scope = MandateScope(
        EntityId.parse(new["account_id"]),
        INSTRUMENTS,
        (new["strategy_ref"],),
        tuple(after["mandates"][1]["scope"]["sessions"]),
        frozenset({ApprovalAction.OPEN}),
        Decimal("1"),
        "risk://unchanged",
        "notify://unchanged",
        "escalate://unchanged",
    )
    assert all(
        scope.matches(
            EntityId.parse(new["account_id"]),
            instrument,
            new["strategy_ref"],
            "provider-day-1",
            ApprovalAction.OPEN,
            Decimal("1"),
        )
        for instrument in INSTRUMENTS
    )
    assert not scope.matches(
        EntityId.parse(new["account_id"]),
        "SHFE.AG2702",
        new["strategy_ref"],
        "provider-day-1",
        ApprovalAction.OPEN,
        Decimal("1"),
    )


@pytest.mark.parametrize(
    "change,match",
    [
        ({"real_routing_enabled": True}, "EXACT_AUTHORIZED"),
        ({"instruments": list(INSTRUMENTS) + ["SHFE.AG2702"]}, "EXACT_AUTHORIZED"),
        ({"mandate_version": 1}, "APPEND_ONLY"),
    ],
)
def test_rejects_unrequested_scope_or_authority_changes_without_writes(authority, change, match):
    e, cfg, new, now = authority
    before = read(e)
    with pytest.raises(ValueError, match=match):
        apply(e, cfg, {**new, **change}, now)
    assert read(e) == before


def test_expired_authority_and_stale_generation_fail_closed(authority):
    e, cfg, new, now = authority
    before = read(e)
    with pytest.raises(ValueError, match="EXPIRED"):
        apply(e, cfg, new, datetime.fromisoformat(CUTOFF) + timedelta(seconds=1))
    assert read(e) == before
    with e.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        with pytest.raises(ValueError, match="CURRENT_PRODUCER_GENERATION"):
            append_authorized_universe(
                c, cfg, new, expected_generation=26, now=now, qualification_ref="q:reviewed", evidence_ref="e:user"
            )
    assert read(e) == before
