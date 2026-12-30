"""ARCH007 reviewed producer/authority candidate. Prepare is read-only.

Apply never resumes control. It requires a paused account and unchanged account
configuration, and cannot raise the old economic limits or add instruments.
"""

from __future__ import annotations
import argparse
import json
import runpy
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.decision import (
    SimulationAutonomyMandate,
    AutonomyModeBinding,
    MandateScope,
    MandateStatus,
    ApprovalAction,
    AutonomyMode,
    BindingStatus,
)
from futures_agent_os.decision.producer_fence import transition, normalized, lock_account
from futures_agent_os.shared_kernel import EntityId, RecordedAt


def prepare(c, args):
    account = c.execute(text("SELECT * FROM fao.grok_simulation_account")).mappings().one()
    config = account["config"]
    # A migration may retain the existing AG grant; it never generalizes it.
    if args.instrument.upper() != "SHFE.AG2612" or args.strategy != "grok-bot-discretionary-v1":
        raise ValueError("AG_EXISTING_POLICY_ONLY")
    now = RecordedAt.from_datetime(datetime.now(UTC))
    expires = RecordedAt.parse(args.expires_at)
    if expires.value <= now.value:
        raise ValueError("EXPLICIT_FUTURE_DELIVERY_CUTOFF_REQUIRED")
    account_id = EntityId("simulation_account", account["account_id"])
    risk = runpy.run_path(str(Path(__file__).with_name("run_grok_simulation_service.py")))["owner_constitution"]()
    scope = MandateScope(
        account_id,
        (args.instrument.upper(),),
        (args.strategy,),
        tuple(sorted(args.session)),
        frozenset({ApprovalAction.OPEN}),
        min(Decimal(str(config["maximum_lots_per_contract"])), risk.max_quantity),
        risk.ref,
        "notify://futures-agent-os",
        "escalate://pause-new-open",
    )
    mandate = SimulationAutonomyMandate(
        EntityId.new("mandate"), 1, MandateStatus.ACTIVE, scope, expires, now, "user:operator"
    )
    binding = AutonomyModeBinding(
        EntityId.new("mode_binding"),
        1,
        AutonomyMode.AUTONOMOUS_SIMULATION,
        BindingStatus.ACTIVE,
        account_id,
        mandate.mandate_id,
        1,
        args.run_versions,
        expires,
        now,
        scope.sha256,
        "scan://arch007-calendar",
        "universe://ag2612-only",
        args.qualified_ref,
        "EXISTING_AG_PRODUCER_MIGRATION",
        "user:operator",
        args.evidence_ref,
    )
    raw = {
        "account_id": str(account_id.value),
        "instruments": list(scope.instruments),
        "strategies": list(scope.strategies),
        "sessions": list(scope.sessions),
        "actions": ["OPEN"],
        "quantity_ceiling": str(scope.quantity_ceiling),
    }
    risk_ceiling = min(
        risk.max_single_loss,
        Decimal(str(config["initial_cash"])) * Decimal(str(config["maximum_single_loss_ratio"])),
    )
    return normalized(
        {
            "schema_version": "arch007-producer-candidate/1",
            "account_id": str(account_id.value),
            "account_config_sha256": account["config_sha256"],
            "decision_scope": args.scope,
            "strategy_ref": args.strategy,
            "config_version": args.config_version,
            "expected_generation": args.expected_generation,
            "expires_at": expires.value,
            "created_at": now.value,
            "mandate_id": str(mandate.mandate_id.value),
            "binding_id": str(binding.binding_id.value),
            "scope": raw,
            "scope_sha256": scope.sha256,
            "authority_sha256": mandate.authorization_hash,
            "binding_sha256": binding.binding_hash,
            "run_versions_sha256": args.run_versions,
            "qualified_artifact_ref": args.qualified_ref,
            "evidence_ref": args.evidence_ref,
            "risk_ref": risk.ref,
            "risk_sha256": risk.content_hash,
            "risk_ceiling": str(risk_ceiling),
            "health_permits": False,
            "real_routing_enabled": False,
        }
    )


def apply(c, v):
    if (
        v["schema_version"] != "arch007-producer-candidate/1"
        or v["real_routing_enabled"] is not False
        or v["health_permits"] is not False
    ):
        raise ValueError("INVALID_SIMULATION_CANDIDATE")
    from uuid import UUID

    account = UUID(v["account_id"])
    lock_account(c, account)
    current = (
        c.execute(text("SELECT * FROM fao.grok_simulation_account WHERE account_id=:id"), {"id": account})
        .mappings()
        .one()
    )
    if current["config_sha256"] != v["account_config_sha256"]:
        raise ValueError("ACCOUNT_CONFIGURATION_CHANGED")
    if not c.execute(text("SELECT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one():
        raise ValueError("REGISTRATION_REQUIRES_PAUSED_CONTROL")
    if (
        v["scope"]["instruments"] != ["SHFE.AG2612"]
        or v["scope"]["strategies"] != ["grok-bot-discretionary-v1"]
        or v["scope"]["actions"] != ["OPEN"]
        or Decimal(v["scope"]["quantity_ceiling"]) > 1
    ):
        raise ValueError("EXISTING_AG_ECONOMIC_SCOPE_REQUIRED")
    params = {**v, "scope_json": json.dumps(v["scope"])}
    c.execute(
        text("""INSERT INTO fao.simulation_autonomy_mandate(mandate_id,version,status,simulation_account_id,environment,scope,scope_sha256,risk_policy_ref,notification_policy_ref,escalation_policy_ref,expires_at,recorded_by,authority_sha256,created_at)
    VALUES(:mandate_id,1,'ACTIVE',:account_id,'sim_prod',CAST(:scope_json AS jsonb),:scope_sha256,:risk_ref,'notify://futures-agent-os','escalate://pause-new-open',:expires_at,'user:operator',:authority_sha256,:created_at)"""),
        params,
    )
    c.execute(
        text("""INSERT INTO fao.autonomy_mode_binding(binding_id,version,mode,binding_status,account_id,mandate_id,mandate_version,run_versions_sha256,binding_sha256,scope_snapshot,scope_sha256,qualified_artifact_ref,expires_at,recorded_at,scan_policy_ref,universe_policy_ref,transition_reason,transition_actor,evidence_ref)
    VALUES(:binding_id,1,'AUTONOMOUS_SIMULATION','ACTIVE',:account_id,:mandate_id,1,:run_versions_sha256,:binding_sha256,CAST(:scope_json AS jsonb),:scope_sha256,:qualified_artifact_ref,:expires_at,:created_at,'scan://arch007-calendar','universe://ag2612-only','EXISTING_AG_PRODUCER_MIGRATION','user:operator',:evidence_ref)"""),
        params,
    )
    c.execute(
        text(
            """INSERT INTO fao.risk_budget_authority(account_id,constitution_ref,constitution_version,constitution_sha256,ceiling) VALUES(:account_id,:risk_ref,1,:risk_sha256,:risk_ceiling) ON CONFLICT(account_id) DO NOTHING"""
        ),
        params,
    )
    c.execute(
        text(
            """INSERT INTO fao.autonomy_health_permit(account_id,environment_policy_ref,permits,valid_until_at,recorded_at) VALUES(:account_id,'environment://simulation-only',false,:expires_at,:created_at) ON CONFLICT(account_id) DO NOTHING"""
        ),
        params,
    )
    return transition(
        c,
        account_id=account,
        decision_scope=v["decision_scope"],
        strategies=(v["strategy_ref"],),
        expected_generation=v["expected_generation"],
        producer_id="internal-main",
        config_version=v["config_version"],
        state="PAUSED_NEW_OPEN",
        evidence_ref=v["evidence_ref"],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["prepare", "apply", "transition"])
    p.add_argument("--database-url", required=True)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--scope")
    p.add_argument("--instrument", default="SHFE.AG2612")
    p.add_argument("--strategy", default="grok-bot-discretionary-v1")
    p.add_argument("--session", action="append", default=[])
    p.add_argument("--expires-at")
    p.add_argument("--run-versions")
    p.add_argument("--qualified-ref")
    p.add_argument("--config-version")
    p.add_argument("--evidence-ref")
    p.add_argument("--expected-generation", type=int, default=0)
    p.add_argument("--state", choices=["ACTIVE", "SHADOW", "PAUSED_NEW_OPEN"], default="PAUSED_NEW_OPEN")
    args = p.parse_args()
    engine = create_engine(args.database_url)
    if args.command == "prepare":
        if not all(
            [
                args.scope,
                args.session,
                args.expires_at,
                args.run_versions,
                args.qualified_ref,
                args.config_version,
                args.evidence_ref,
            ]
        ):
            p.error("prepare requires scope/session/expiry/runversions/qualification/config/evidence")
        with engine.connect() as c:
            value = prepare(c, args)
        args.candidate.write_text(json.dumps(value, indent=2) + "\n")
    else:
        value = json.loads(args.candidate.read_text())
        with engine.begin() as c:
            if args.command == "apply":
                value = apply(c, value)
            else:
                from uuid import UUID

                value = transition(
                    c,
                    account_id=UUID(value["account_id"]),
                    decision_scope=value["decision_scope"],
                    strategies=(value["strategy_ref"],),
                    expected_generation=args.expected_generation,
                    producer_id="internal-main",
                    config_version=value["config_version"],
                    state=args.state,
                    evidence_ref=value["evidence_ref"],
                )
    print(json.dumps(value, indent=2))
    engine.dispose()


if __name__ == "__main__":
    main()
