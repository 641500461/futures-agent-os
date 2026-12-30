"""Read-only canonical owner facts for research, never execution authority."""

from __future__ import annotations
from datetime import datetime, timedelta
from decimal import Decimal
from sqlalchemy import Connection, text
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.shared_kernel import EntityId
from futures_agent_os.learning_review.arch_learning import normalized
from futures_agent_os.learning_review.live_trade_reviews import read_live_trade_reviews
from .arch_shadow import CalendarEvent, digest, utc


class OwnerResearchProjection:
    def __init__(
        self, *, account_id: EntityId, decision_scope: str, strategy_ref: str, constitution: RiskConstitution
    ) -> None:
        self.account_id, self.decision_scope, self.strategy_ref, self.constitution = (
            account_id,
            decision_scope,
            strategy_ref,
            constitution,
        )

    def __call__(self, c: Connection, event: CalendarEvent, cutoff: datetime) -> dict[str, object]:
        if event.account_id != str(self.account_id) or event.decision_scope != self.decision_scope:
            return {"owner_facts_status": "DEFER", "owner_facts_missing": ["EXACT_OWNER_SCOPE_REQUIRED"]}
        params = {
            "account": self.account_id.value,
            "scope": self.decision_scope,
            "strategy": self.strategy_ref,
            "cutoff": cutoff,
        }
        binding = (
            c.execute(
                text("""SELECT b.* FROM fao.arch_producer_binding b JOIN fao.arch_producer_strategy s USING(account_id,decision_scope)
        WHERE b.account_id=:account AND b.decision_scope=:scope AND s.strategy_ref=:strategy"""),
                params,
            )
            .mappings()
            .one_or_none()
        )
        account = (
            c.execute(text("SELECT * FROM fao.grok_simulation_account WHERE account_id=:account"), params)
            .mappings()
            .one_or_none()
        )
        if binding is None or account is None or binding["updated_at"] > cutoff or account["updated_at"] > cutoff:
            return {"owner_facts_status": "DEFER", "owner_facts_missing": ["OWNER_STATE_ABSENT_OR_FUTURE"]}
        lots = [
            dict(r)
            for r in c.execute(
                text("SELECT * FROM fao.grok_simulation_lot WHERE account_id=:account ORDER BY lot_id"), params
            ).mappings()
        ]
        orders = [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT * FROM fao.grok_simulation_order WHERE account_id=:account AND status IN ('WORKING','PARTIALLY_FILLED') AND source_ref='local-simulation:grok-002' ORDER BY order_id"
                ),
                params,
            ).mappings()
        ]
        if any(r["opened_at"] > cutoff for r in lots) or any(r["accepted_at"] > cutoff for r in orders):
            return {"owner_facts_status": "DEFER", "owner_facts_missing": ["POSITION_OR_ORDER_FUTURE"]}
        if account["cash"] != account["initial_cash"] + account["realized_pnl"] - account["fees"]:
            return {"owner_facts_status": "DEFER", "owner_facts_missing": ["ACCOUNT_CONSERVATION_INCONSISTENT"]}
        equity = account["cash"]
        valuation_ref = "cash-only:no-open-lots"
        valuation_basis = []
        if lots:
            mark = (
                c.execute(
                    text(
                        """SELECT * FROM fao.grok_simulation_equity_mark WHERE account_id=:account AND as_of<=:cutoff AND valued_at<=:cutoff ORDER BY valued_at DESC,snapshot_id DESC LIMIT 1"""
                    ),
                    params,
                )
                .mappings()
                .one_or_none()
            )
            basis = {} if mark is None else {r["lot_id"]: r for r in mark["valuation_basis"]["lots"]}
            consistent = (
                mark is not None
                and mark["cash"] == account["cash"]
                and timedelta(0) <= cutoff - mark["as_of"] <= timedelta(seconds=30)
                and str(mark["trading_date"]) == event.trading_date
                and set(basis) == {str(r["lot_id"]) for r in lots}
            )
            if consistent:
                assert mark is not None
                for lot in lots:
                    b = basis[str(lot["lot_id"])]
                    if any(Decimal(b[field]) != lot[field] for field in ("quantity", "average_price", "multiplier")):
                        consistent = False
            if consistent:
                for lot in lots:
                    ref = basis[str(lot["lot_id"])]["mark_snapshot_id"]
                    valued = (
                        c.execute(
                            text(
                                "SELECT m.*,e.status,e.processed_at FROM fao.grok_simulation_market_mark m JOIN fao.grok_simulation_market_event e USING(snapshot_id) WHERE m.snapshot_id=CAST(:snapshot AS uuid)"
                            ),
                            {"snapshot": ref},
                        )
                        .mappings()
                        .one_or_none()
                    )
                    if (
                        valued is None
                        or valued["status"] != "CONSUMED"
                        or valued["instrument"] != lot["instrument"]
                        or str(valued["trading_date"]) != event.trading_date
                        or valued["processed_at"] > cutoff
                        or not timedelta(0) <= cutoff - valued["as_of"] <= timedelta(seconds=30)
                    ):
                        consistent = False
            if not consistent:
                return {
                    "owner_facts_status": "DEFER",
                    "owner_facts_missing": ["FRESH_COMPLETE_CANONICAL_EQUITY_MARK_REQUIRED"],
                }
            assert mark is not None
            equity = mark["equity"]
            valuation_ref = "equity-mark:" + str(mark["snapshot_id"])
            valuation_basis = mark["valuation_basis"]
        future_reduction = c.execute(
            text(
                "SELECT EXISTS(SELECT 1 FROM fao.arch_risk_reduction WHERE request->>'position_id'=ANY(:positions) AND recorded_at>:cutoff)"
            ),
            {"positions": ["position_lot_" + str(r["lot_id"]) for r in lots], "cutoff": cutoff},
        ).scalar_one()
        if future_reduction:
            return {"owner_facts_status": "DEFER", "owner_facts_missing": ["POSITION_PROTECTION_STATE_FUTURE"]}
        if equity < 0:
            return {"owner_facts_status": "DEFER", "owner_facts_missing": ["NEGATIVE_ACCOUNT_EQUITY"]}
        exposure: dict[str, dict[str, Decimal]] = {}
        for lot in lots:
            bucket = exposure.setdefault(
                lot["instrument"],
                {
                    "open_quantity": Decimal(0),
                    "pending_open_quantity": Decimal(0),
                    "position_margin": Decimal(0),
                    "pending_margin": Decimal(0),
                },
            )
            bucket["open_quantity"] += lot["quantity"]
            bucket["position_margin"] += lot["margin"]
        for order in orders:
            bucket = exposure.setdefault(
                order["instrument"],
                {
                    "open_quantity": Decimal(0),
                    "pending_open_quantity": Decimal(0),
                    "position_margin": Decimal(0),
                    "pending_margin": Decimal(0),
                },
            )
            bucket["pending_open_quantity"] += order["quantity"] - order["filled_quantity"]
            bucket["pending_margin"] += (
                order["reserved_margin"] * (order["quantity"] - order["filled_quantity"]) / order["quantity"]
            )
        common = {
            "owner": "deterministic_domain",
            "schema_version": "owner-research-snapshot-v1",
            "account_id": event.account_id,
            "decision_scope": event.decision_scope,
            "as_of": utc(cutoff).isoformat(),
            "available_at": utc(cutoff).isoformat(),
            "availability_semantics": "Observed committed state in the declared REPEATABLE READ snapshot",
            "execution_authority": False,
        }
        portfolio = normalized(
            {
                **common,
                "cash": str(account["cash"]),
                "equity": str(equity),
                "realized_pnl": str(account["realized_pnl"]),
                "fees": str(account["fees"]),
                "account_config_sha256": account["config_sha256"],
                "account_updated_at": account["updated_at"],
                "positions": [{**row, "position_id": str(EntityId("position_lot", row["lot_id"]))} for row in lots],
                "pending_orders": orders,
                "exposures": exposure,
                "valuation_ref": valuation_ref,
                "valuation_basis": valuation_basis,
                "position_state_sha256": digest(normalized(lots)),
            }
        )
        portfolio["source_ref"] = "owner:portfolio:" + digest(portfolio)
        output = {"portfolio_facts": portfolio, "owner_facts_status": "PARTIAL", "owner_facts_missing": []}
        output["trade_review_inputs"] = read_live_trade_reviews(
            c,
            account_id=str(self.account_id),
            instrument=event.instrument,
            decision_scope=self.decision_scope,
            as_of=cutoff,
        )
        authority = (
            c.execute(text("SELECT * FROM fao.risk_budget_authority WHERE account_id=:account"), params)
            .mappings()
            .one_or_none()
        )
        reservations = [
            dict(r)
            for r in c.execute(
                text("SELECT * FROM fao.risk_budget_reservation WHERE account_id=:account ORDER BY reservation_id"),
                params,
            ).mappings()
        ]
        if (
            authority is None
            or authority["updated_at"] > cutoff
            or authority["constitution_ref"] != self.constitution.ref
            or authority["constitution_version"] != self.constitution.version
            or authority["constitution_sha256"] != self.constitution.content_hash
            or any(
                r[k] is not None and r[k] > cutoff
                for r in reservations
                for k in ("created_at", "consumed_at", "released_at")
            )
        ):
            output["owner_facts_missing"] = ["CURRENT_CANONICAL_RISK_AUTHORITY_REQUIRED"]
            return output
        # Exact active-HELD definition used by reserve_risk_budget SQL. CONSUMED
        # reservations are not re-counted as HELD alongside their order/lot.
        active = [r for r in reservations if r["reservation_status"] == "HELD" and r["expires_at"] > cutoff]
        held = sum((r["worst_case_loss"] for r in active), Decimal(0))
        remaining = max(Decimal(0), authority["ceiling"] - held)
        single = min(
            self.constitution.max_single_loss, equity * Decimal(str(account["config"]["maximum_single_loss_ratio"]))
        )
        control = c.execute(text("SELECT * FROM fao.grok_operator_control WHERE singleton")).mappings().one_or_none()
        health = (
            c.execute(text("SELECT * FROM fao.autonomy_health_permit WHERE account_id=:account"), params)
            .mappings()
            .one_or_none()
        )
        if (control is not None and control["updated_at"] > cutoff) or (
            health is not None and health["recorded_at"] > cutoff
        ):
            output["owner_facts_missing"] = ["CONTROL_OR_HEALTH_STATE_FUTURE"]
            return output
        limits = normalized(
            {
                "constitution_ref": self.constitution.ref,
                "constitution_version": self.constitution.version,
                "constitution_sha256": self.constitution.content_hash,
                "max_single_loss": self.constitution.max_single_loss,
                "max_margin": self.constitution.max_margin,
                "max_quantity": self.constitution.max_quantity,
                "max_daily_drawdown": self.constitution.max_daily_drawdown,
                "kill_switch": self.constitution.kill_switch,
                "account_config": account["config"],
                "authority_ceiling": authority["ceiling"],
                "single_request_cap": single,
            }
        )
        risk = normalized(
            {
                **common,
                "position_stop_risk_at_basis": str(
                    sum(
                        (
                            max(
                                Decimal(0),
                                (r["average_price"] - r["stop_price"])
                                * (Decimal(1) if r["direction"] == "LONG" else Decimal(-1)),
                            )
                            * r["quantity"]
                            * r["multiplier"]
                            for r in lots
                        ),
                        Decimal(0),
                    )
                ),
                "pending_open_approved_risk_cap": str(
                    sum(
                        (
                            r["approved_loss_cap"] * (r["quantity"] - r["filled_quantity"]) / r["quantity"]
                            for r in orders
                        ),
                        Decimal(0),
                    )
                ),
                "reserved_risk": str(held),
                "available_risk": str(max(Decimal(0), min(remaining, single))),
                "risk_status": "BLOCKED" if self.constitution.kill_switch else "APPROVE",
                "risk_status_semantics": "RESEARCH_CAPACITY_FACTS_COMPUTABLE_NOT_TRADE_APPROVAL",
                "limits": limits,
                "authority": dict(authority),
                "reservations": active,
                "reservation_state_refs": [
                    {
                        "reservation_id": r["reservation_id"],
                        "state_version": r["state_version"],
                        "status": r["reservation_status"],
                    }
                    for r in reservations
                ],
                "control": None
                if control is None
                else {
                    "paused": control["paused"],
                    "stop_fence_present": control["stop_token"] is not None,
                    "updated_at": control["updated_at"],
                    "request_id": control["request_id"],
                },
                "producer": dict(binding),
                "last_admission_evaluation": {
                    "record_type": "LAST_ADMISSION_EVALUATION",
                    "stored_health_permit": None if health is None else dict(health),
                    "current_intent_health": "NOT_EVALUATED",
                    "evaluation_mode": "JIT_ON_COMPLETE_INTENT",
                    "semantics": "Historical admission state only. Research may propose a complete intent without inferring current execution permission from this stored row. Canonical owner must reevaluate current inputs and may reject.",
                },
                "execution_checks": "NOT_EVALUATED; mandate/mode/health/current market/rules/reviews/sizing/finalgate are re-read by canonical owner",
            }
        )
        risk["source_ref"] = "owner:risk:" + digest(risk)
        output.update(risk_facts=risk, owner_facts_status="AVAILABLE", owner_facts_missing=[])
        return output
