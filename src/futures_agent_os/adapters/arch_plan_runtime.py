"""Explicit isolated full-plan application entrypoint, never a production switch.

Trusted composition supplies current facts and specialist verification ports.
The agent-facing value is only FullTradeIntent; all effects use existing owners
and commit in the same SQL transaction as the durable request result.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_FLOOR
from datetime import timedelta
from typing import Callable, Any

from sqlalchemy import Connection, Engine, text

from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.decision import (
    AutonomyModeBinding,
    ExecutionOrigin,
    SimulationAutonomyMandate,
    TradeDirection,
    AutonomyGate,
    BasisIssuanceRegistry,
    PreflightOutcome,
)
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.decision.postgres_repository import PostgresAutonomyRepository
from futures_agent_os.decision.submit_trade_plan import SubmitTradePlanService
from futures_agent_os.portfolio_risk import RiskBudgetLedger, RiskConstitution
from futures_agent_os.shared_kernel import RecordedAt
from futures_agent_os.reference_market_data import MarketSnapshot
from .quote_review_path import QuoteReviewPath


@dataclass(frozen=True, slots=True)
class ExecutionFacts:
    market: MarketSnapshot
    mandate: SimulationAutonomyMandate
    binding: AutonomyModeBinding
    constitution: RiskConstitution
    qualified: bool
    health_permits: bool
    session: str
    health_valid_until: RecordedAt | None = None
    owner_checked_at: RecordedAt | None = None


class CanonicalPlanRuntime:
    """Executable owner composition for an explicitly disposable simulation DB.

    read_facts is called after the account lock, on every new request. It must
    retrieve current market/rule/authority/risk facts; it cannot reuse the
    proposal's research snapshot. Independent artifact verification happens
    against the original proposal before any owner recomputation.
    """

    authoritative_clock = False

    def __init__(
        self,
        engine: Engine,
        *,
        read_facts: Callable[[Connection, RecordedAt], ExecutionFacts],
        verify_specialists: Callable[[Connection, FullTradeIntent], bool] | None = None,
        quote_path: QuoteReviewPath | None = None,
    ) -> None:
        self.engine = engine
        self.read_facts = read_facts
        self.verify_specialists = verify_specialists
        self.quote_path = quote_path
        self.simulation = PersistentSimulation()

    def submit_payload(self, request_key: str, payload: dict[str, object], *, now: RecordedAt) -> dict[str, Any]:
        """Bounded model/tool output port; candidates cannot be promoted implicitly.

        Complete plan reviews are registered with record_full_plan_review by the
        specialist runner before this call. All trade authority is still read
        from the canonical owners at submit time.
        """
        try:
            intent = FullTradeIntent.hydrate(payload)
        except ValueError, TypeError, KeyError, ArithmeticError:
            return {"outcome": "DEFER", "reason": "FULL_PLAN_PHASE_REQUIRED", "order_id": None}
        return self.submit(request_key, intent, now=now)

    def submit(
        self,
        request_key: str,
        intent: FullTradeIntent,
        *,
        now: RecordedAt,
        producer_claim: dict[str, Any] | None = None,
        workflow_fence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(intent, FullTradeIntent) or not request_key or any(c.isspace() for c in request_key):
            raise ValueError("submit requires a stable request key and full versioned intent")
        with self.engine.begin() as connection:
            # Same lock order as PersistentSimulation and the service-stop guard.
            control = (
                connection.execute(text("SELECT * FROM fao.grok_operator_control WHERE singleton FOR UPDATE"))
                .mappings()
                .one_or_none()
            )
            account = self.simulation._account(connection)
            if self.authoritative_clock:
                now = RecordedAt.from_datetime(connection.execute(text("SELECT clock_timestamp()")).scalar_one())
            previous = (
                connection.execute(
                    text("SELECT * FROM fao.arch_trade_intent WHERE request_key=:key"), {"key": request_key}
                )
                .mappings()
                .one_or_none()
            )
            if previous is not None:
                if previous["requested_sha256"] != intent.digest:
                    raise ValueError("request key reused with different full intent")
                return dict(previous)
            same_plan = (
                connection.execute(
                    text("""SELECT * FROM fao.arch_trade_intent
                WHERE requested->'plan'->>'plan_id'=:plan AND requested->'plan'->>'version'=:version
                ORDER BY recorded_at LIMIT 1"""),
                    {"plan": str(intent.plan.plan_id), "version": str(intent.plan.version)},
                )
                .mappings()
                .one_or_none()
            )
            if same_plan is not None:
                if same_plan["requested_sha256"] != intent.digest:
                    raise ValueError("plan version reused with different full intent")
                connection.execute(
                    text("""INSERT INTO fao.arch_trade_intent
                    SELECT :key,requested_sha256,requested,outcome,reason,resolved,execution_facts,order_id,recorded_at
                    FROM fao.arch_trade_intent WHERE request_key=:previous"""),
                    {"key": request_key, "previous": same_plan["request_key"]},
                )
                return dict(
                    connection.execute(
                        text("SELECT * FROM fao.arch_trade_intent WHERE request_key=:key"), {"key": request_key}
                    )
                    .mappings()
                    .one()
                )
            try:
                facts = self.read_facts(connection, now)
                if facts.owner_checked_at is not None:
                    now = facts.owner_checked_at
            except ValueError, TimeoutError:
                connection.execute(
                    text("""INSERT INTO fao.arch_trade_intent
                    (request_key,requested_sha256,requested,outcome,reason,execution_facts,recorded_at)
                    VALUES (:key,:sha,CAST(:requested AS jsonb),'DEFER','EXECUTION_FACTS_UNAVAILABLE','{}',:now)"""),
                    {
                        "key": request_key,
                        "sha": intent.digest,
                        "requested": json.dumps(intent.payload()),
                        "now": now.value,
                    },
                )
                return dict(
                    connection.execute(
                        text("SELECT * FROM fao.arch_trade_intent WHERE request_key=:key"), {"key": request_key}
                    )
                    .mappings()
                    .one()
                )
            market = facts.market
            fact_payload = {
                "snapshot": market.expected_content_sha256,
                "rule_id": str(market.rule_resolution.rule.rule_id),
                "rule_version": market.rule_resolution.rule.version,
                "mandate": facts.mandate.authorization_hash,
                "binding": facts.binding.binding_hash,
                "risk": facts.constitution.content_hash,
                "account_cash": str(account["cash"]),
                "account_config": account["config_sha256"],
                "account_updated_at": str(account["updated_at"]),
                "observed_at": now.to_dict()["recorded_at"],
            }
            resolved = None
            order_id = None
            outcome = "REJECT"
            # Failure leaves only the requested/rejected record. No orphan authorization,
            # reservation or simulated order can commit after downstream admission fails.
            try:
                with connection.begin_nested():
                    if control is None:
                        raise ValueError("DEFER:OPERATOR_CONTROL_UNAVAILABLE")
                    from futures_agent_os.decision.producer_fence import require_producer, INTERNAL_PRODUCER

                    if workflow_fence is not None:
                        row = (
                            connection.execute(
                                text("""SELECT lease_owner,fencing_token,lease_expires_at,clock_timestamp() AS now
                        FROM agent_checkpoint.v3_autonomy_workflow_run WHERE run_id=:run FOR SHARE"""),
                                {"run": workflow_fence["run_id"]},
                            )
                            .mappings()
                            .one_or_none()
                        )
                        if (
                            row is None
                            or row["lease_owner"] != workflow_fence["lease_owner"]
                            or row["fencing_token"] != workflow_fence["fencing_token"]
                            or row["lease_expires_at"] is None
                            or row["lease_expires_at"] <= row["now"]
                        ):
                            raise ValueError("WORKFLOW_FENCE_STALE")
                    require_producer(
                        connection,
                        intent.plan.account_id.value,
                        intent.plan.strategy_ref,
                        producer_claim,
                        route=INTERNAL_PRODUCER,
                    )
                    self.simulation._eligible(market, now)
                    plan = intent.plan
                    if intent.entry_kind != "MARKET_WITHIN_BAND" or intent.protection_kind != "ABSOLUTE_PRICE":
                        raise ValueError("DEFER:UNREPRESENTABLE_ENTRY_OR_STRUCTURE_STOP")
                    if plan.created_at.value > now.value or plan.expires_at.value <= now.value:
                        raise ValueError("DEFER:PLAN_EXPIRED_OR_FUTURE")
                    from futures_agent_os.agent_orchestration.full_plan_reviews import verify_stored_plan_reviews

                    verified = verify_stored_plan_reviews(connection, intent, now)
                    if verified and self.verify_specialists is not None:
                        verified = self.verify_specialists(connection, intent)
                    if intent.critic_plan_hash != plan.plan_hash or not verified:
                        raise ValueError("DEFER:REQUIRED_SPECIALIST_ARTIFACTS_UNVERIFIED")
                    if plan.account_id.value != account["account_id"]:
                        raise ValueError("ACCOUNT_MISMATCH")
                    if intent.thesis_predicate.metric not in {"bid", "ask", "mid", "elapsed_seconds"}:
                        raise ValueError("DEFER:UNREPRESENTABLE_THESIS_PREDICATE")
                    if facts.session != market.trading_date_resolution.session_name:
                        raise ValueError("SESSION_SCOPE_MISMATCH")
                    rule = market.rule_resolution.rule
                    if plan.instrument != rule.instrument.reference_id:
                        raise ValueError("CONTRACT_MISMATCH")
                    if self.quote_path is not None:
                        # Recheck the exact Q4 chosen under the owner locks. A
                        # returned price cannot revive an invalidated proposal.
                        self.quote_path.validate(intent, market, now)
                        if plan.quantity != 1:
                            raise ValueError("DEFER:QUOTE_REVIEW_ONE_LOT_REQUIRED")
                        # The screen allows one opening per contract/trading day.
                        # A closed lot no longer exists, so use the original fill's
                        # trading-date mark. Unfilled cancellations cost no slot.
                        already_opened = connection.scalar(
                            text("""SELECT EXISTS (
                                SELECT 1 FROM fao.grok_simulation_order o
                                LEFT JOIN fao.grok_simulation_fill f USING (order_id)
                                LEFT JOIN fao.grok_simulation_market_mark m ON m.snapshot_id=f.snapshot_id
                                WHERE o.account_id=:account AND o.instrument=:instrument
                                  AND o.source_ref='local-simulation:grok-002'
                                  AND (o.status IN ('WORKING','PARTIALLY_FILLED')
                                       OR m.trading_date=:day
                                       OR (o.filled_quantity>0 AND m.trading_date IS NULL))
                            )"""),
                            dict(
                                account=account["account_id"],
                                instrument=plan.instrument,
                                day=market.trading_date_resolution.trading_date.value,
                            ),
                        )
                        if already_opened:
                            raise ValueError("DEFER:QUOTE_REVIEW_DAILY_OPEN_LIMIT")
                        # Durable owner fact for the next (strictly later)
                        # simulated fill event, including after a restart.
                        fact_payload["screened_quote_entry"] = True
                    quote = market.active_observations[-1]
                    quote_price = quote.ask_price if plan.direction is TradeDirection.LONG else quote.bid_price
                    if quote_price is None:
                        raise ValueError("DEFER:TWO_SIDED_QUOTE_MISSING")
                    price = Decimal(str(quote_price.amount))
                    if not intent.entry_lower <= price <= intent.entry_upper:
                        raise ValueError("DEFER:ENTRY_CONDITION_NO_LONGER_HOLDS")
                    stop = plan.protection.stop_price
                    tick = Decimal(str(rule.tick_size.amount))
                    lower, upper = (
                        Decimal(str(rule.price_limits.lower_limit.amount)),
                        Decimal(str(rule.price_limits.upper_limit.amount)),
                    )
                    prices = [stop, price, intent.entry_lower, intent.entry_upper]
                    if plan.protection.take_profit_price is not None:
                        prices.append(plan.protection.take_profit_price)
                    if any(p % tick or p < lower or p > upper for p in prices):
                        raise ValueError("STRUCTURE_PRICE_OFF_TICK_OR_LIMIT")
                    if (plan.direction is TradeDirection.LONG and stop >= price) or (
                        plan.direction is TradeDirection.SHORT and stop <= price
                    ):
                        raise ValueError("DEFER:STRUCTURE_INVALID_AT_CURRENT_ENTRY")
                    tp = plan.protection.take_profit_price
                    if tp is not None and (
                        (plan.direction is TradeDirection.LONG and tp <= price)
                        or (plan.direction is TradeDirection.SHORT and tp >= price)
                    ):
                        raise ValueError("DEFER:EXIT_INVALID_AT_CURRENT_ENTRY")
                    deadline = plan.protection.time_limit_at
                    if deadline is not None and deadline.value <= now.value:
                        raise ValueError("DEFER:EXIT_DEADLINE_PASSED")
                    equity = self.simulation._equity(connection, account, market, now)
                    if equity is None:
                        raise ValueError("DEFER:FRESH_ACCOUNT_EQUITY_UNAVAILABLE")
                    requested_preflight = AutonomyGate.preflight(
                        SubmitTradePlanService._request(
                            plan,
                            execution_origin=ExecutionOrigin.AUTONOMOUS_AGENT,
                            snapshot_hash=market.expected_content_sha256,
                            snapshot_expires_at=RecordedAt.from_datetime(market.as_of.value + timedelta(seconds=30)),
                            run_versions_hash=facts.binding.run_versions_hash,
                            session=facts.session,
                        ),
                        facts.mandate,
                        facts.binding,
                        qualified=facts.qualified,
                        health_permits=facts.health_permits,
                        now=now,
                        approval_allowed=False,
                        basis_registry=BasisIssuanceRegistry(),
                    )
                    fact_payload["requested_preflight"] = requested_preflight.reason
                    if requested_preflight.outcome is not PreflightOutcome.AUTHORIZED:
                        raise ValueError(requested_preflight.reason)
                    multiplier = Decimal(str(rule.multiplier.amount))
                    step = Decimal(str(rule.minimum_order_quantity.amount))
                    cap = min(
                        intent.target_risk,
                        plan.protection.max_loss,
                        facts.constitution.max_single_loss,
                        equity["equity"] * Decimal(str(account["config"]["maximum_single_loss_ratio"])),
                    )
                    existing_exposure = connection.execute(
                        text("""SELECT
                        coalesce((SELECT sum(quantity) FROM fao.grok_simulation_lot WHERE instrument=:instrument),0)
                        +coalesce((SELECT sum(quantity-filled_quantity) FROM fao.grok_simulation_order
                            WHERE instrument=:instrument AND source_ref='local-simulation:grok-002'
                            AND status IN ('WORKING','PARTIALLY_FILLED')),0)"""),
                        {"instrument": plan.instrument},
                    ).scalar_one()
                    remaining_quantity = (
                        Decimal(str(account["config"]["maximum_lots_per_contract"])) - existing_exposure
                    )
                    quantity = min(
                        plan.quantity,
                        facts.constitution.max_quantity,
                        remaining_quantity,
                        cap / (abs(price - stop) * multiplier),
                    )
                    quantity = (quantity / step).to_integral_value(rounding=ROUND_FLOOR) * step
                    if quantity <= 0:
                        raise ValueError("RISK_BUDGET_BELOW_MINIMUM_LOT")
                    owner_plan = replace(
                        plan,
                        entry_price=price,
                        quantity=quantity,
                        protection=replace(plan.protection, max_loss=abs(price - stop) * quantity * multiplier),
                        snapshot_ref="sha256:" + market.expected_content_sha256,
                        expires_at=min(
                            (
                                plan.expires_at,
                                RecordedAt.from_datetime(market.as_of.value + timedelta(seconds=30)),
                                facts.health_valid_until or plan.expires_at,
                            ),
                            key=lambda t: t.value,
                        ),
                    )
                    ledger = RiskBudgetLedger(
                        facts.constitution.max_single_loss,
                        facts.constitution.ref,
                        facts.constitution.version,
                        facts.constitution.content_hash,
                    )
                    result = SubmitTradePlanService(
                        constitution=facts.constitution, risk_ledger=ledger
                    )._submit_durable(
                        owner_plan,
                        durable_repository=PostgresAutonomyRepository(),
                        durable_connection=connection,
                        now=now,
                        execution_origin=ExecutionOrigin.AUTONOMOUS_AGENT,
                        snapshot_hash=market.expected_content_sha256,
                        snapshot_expires_at=owner_plan.expires_at,
                        run_versions_hash=facts.binding.run_versions_hash,
                        session=facts.session,
                        mandate=facts.mandate,
                        binding=facts.binding,
                        qualified=facts.qualified,
                        health_permits=facts.health_permits,
                        data_quality=Decimal(1),
                        contract_multiplier=multiplier,
                        contract_margin_ratio=Decimal(str(rule.margin.initial_ratio.value)),
                        current_margin=self.simulation.state(connection).margin,
                        daily_drawdown=max(
                            Decimal(0), (account["daily_start_equity"] or equity["equity"]) - equity["equity"]
                        ),
                        days_to_delivery=(
                            rule.delivery_restrictions.new_open_forbidden_from.value
                            - market.trading_date_resolution.trading_date.value
                        ).days,
                    )
                    if result.order is None or result.order.quantity != owner_plan.quantity:
                        raise ValueError(result.reason)
                    order = self.simulation.accept_proposal(
                        connection,
                        request_key="arch:" + request_key,
                        proposal=owner_plan,
                        producer_claim=producer_claim,
                        snapshot=market,
                        constitution=facts.constitution,
                        now=now,
                    )
                    if order is None:
                        raise ValueError("OWNER_DID_NOT_ACCEPT_PLAN")
                    connection.execute(
                        text("""UPDATE fao.grok_simulation_order SET
                        entry_lower=:lower,entry_upper=:upper,take_profit_price=:tp,time_limit_at=:deadline,
                        approved_loss_cap=least(approved_loss_cap,:cap) WHERE order_id=:id"""),
                        {
                            "lower": intent.entry_lower,
                            "upper": intent.entry_upper,
                            "tp": tp,
                            "deadline": deadline.value if deadline else None,
                            "cap": min(cap, owner_plan.protection.max_loss),
                            "id": order.order_id.value,
                        },
                    )
                    from futures_agent_os.decision.trade_contracts import _canonical_value

                    fact_payload["canonical_submission"] = {
                        key: _canonical_value(getattr(result, key))
                        for key in ("basis", "reservation", "receipt", "risk", "protection", "execution_plan")
                    }
                    resolved = owner_plan.to_dict()
                    order_id = order.order_id.value
                    outcome, reason = "RESOLVED", "CURRENT_PRICE_INTEGER_LOTS_STRUCTURE_STOP_PRESERVED"
            except ValueError as error:
                reason = str(error)
                outcome = "DEFER" if reason.startswith("DEFER:") else "REJECT"
            connection.execute(
                text("""INSERT INTO fao.arch_trade_intent
                (request_key,requested_sha256,requested,outcome,reason,resolved,execution_facts,order_id,recorded_at)
                VALUES (:key,:digest,CAST(:requested AS jsonb),:outcome,:reason,CAST(:resolved AS jsonb),
                        CAST(:facts AS jsonb),:order,:now)"""),
                {
                    "key": request_key,
                    "digest": intent.digest,
                    "requested": json.dumps(intent.payload()),
                    "outcome": outcome,
                    "reason": reason,
                    "resolved": json.dumps(resolved),
                    "facts": json.dumps(fact_payload),
                    "order": order_id,
                    "now": now.value,
                },
            )
            return dict(
                connection.execute(
                    text("SELECT * FROM fao.arch_trade_intent WHERE request_key=:key"), {"key": request_key}
                )
                .mappings()
                .one()
            )

    def market_event(self, market: MarketSnapshot, *, now: RecordedAt, record_evidence=None) -> tuple[object, ...]:
        """Hard protection runs without any model or notification port."""
        with self.engine.begin() as connection:
            fills = self.simulation.consume_snapshot(connection, market, now)
            if record_evidence is not None:
                record_evidence(connection, market, now, {"fills": fills, "reductions": ()})
        self._thesis_watch(
            market, now=now, event_ref=market.expected_content_sha256, kind="MARKET", record_evidence=record_evidence
        )
        return fills

    def submit_reduction(self, request: object, *, market: MarketSnapshot, now: RecordedAt) -> dict[str, Any]:
        from futures_agent_os.accounting_settlement.persistent_reduction import apply_risk_reduction
        from futures_agent_os.decision.risk_reduction import RiskReductionRequest

        if not isinstance(request, RiskReductionRequest):
            raise TypeError("Thesis Watch may only propose canonical risk reduction requests")
        with self.engine.begin() as connection:
            return apply_risk_reduction(connection, request, market=market, now=now)

    def clock_event(self, market: MarketSnapshot, *, now: RecordedAt, event_ref: str) -> tuple[dict[str, Any], ...]:
        return self._thesis_watch(market, now=now, event_ref=event_ref, kind="CLOCK")

    def _thesis_watch(
        self, market: MarketSnapshot, *, now: RecordedAt, event_ref: str, kind: str, record_evidence=None
    ) -> tuple[dict[str, Any], ...]:
        """Replayable P2 predicate and time exit; proposes a T4-SAFE command only.

        No LLM is on the hard protection path. Agent semantic HOLD/REDUCE/CLOSE
        proposals can use submit_reduction independently with the observed
        position version. Missing/unsupported metrics leave the hard stop live.
        """
        from futures_agent_os.accounting_settlement.persistent_reduction import apply_risk_reduction
        from futures_agent_os.decision.risk_reduction import ProtectionTriggerKind, RiskReductionRequest
        from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
        from futures_agent_os.shared_kernel import EntityId

        if not event_ref or any(c.isspace() for c in event_ref):
            raise ValueError("watch event requires a canonical source reference")
        with self.engine.begin() as connection:
            connection.execute(text("SELECT singleton FROM fao.grok_operator_control WHERE singleton FOR UPDATE"))
            self.simulation._account(connection)
            self.simulation._eligible(market, now)
            quote = market.active_observations[-1]
            if quote.bid_price is None or quote.ask_price is None:
                return ()
            bid, ask = Decimal(str(quote.bid_price.amount)), Decimal(str(quote.ask_price.amount))
            rows = (
                connection.execute(
                    text("""SELECT l.*,i.requested,o.time_limit_at FROM fao.grok_simulation_lot l
                JOIN fao.grok_simulation_fill f ON f.fill_id=l.source_fill_id
                JOIN fao.grok_simulation_order o ON o.order_id=f.order_id
                JOIN fao.arch_trade_intent i ON i.order_id=o.order_id
                WHERE l.instrument=:instrument ORDER BY l.lot_id"""),
                    {"instrument": market.rule_resolution.rule.instrument.reference_id},
                )
                .mappings()
                .all()
            )
            results = []
            for row in rows:
                if row["opened_at"] >= now.value:
                    continue
                predicate = row["requested"]["thesis_predicate"]
                spec = ThesisInvalidationSpec(
                    predicate["metric"], predicate["operator"], Decimal(predicate["threshold"]), predicate["version"]
                )
                observations = {
                    "bid": bid,
                    "ask": ask,
                    "mid": (bid + ask) / 2,
                    "elapsed_seconds": Decimal(str((now.value - row["opened_at"]).total_seconds())),
                }
                timed_out = row["time_limit_at"] is not None and row["time_limit_at"] <= now.value
                if spec.metric not in observations:
                    continue
                if not timed_out and not spec.invalidated(observations):
                    continue
                key = f"arch-watch:{kind}:{event_ref}:{row['lot_id']}"
                prior = (
                    connection.execute(
                        text("SELECT * FROM fao.arch_risk_reduction WHERE request_key=:key"), {"key": key}
                    )
                    .mappings()
                    .one_or_none()
                )
                if prior is not None:
                    results.append(dict(prior))
                    continue
                request = RiskReductionRequest(
                    EntityId.deterministic("reduction_request", key),
                    EntityId("position_lot", row["lot_id"]),
                    row["position_version"],
                    Decimal(0),
                    None,
                    ProtectionTriggerKind.TIME_STOP if timed_out else ProtectionTriggerKind.THESIS_INVALIDATION,
                    key,
                    now,
                    source_ref=f"watch:{kind}:{event_ref}",
                )
                results.append(apply_risk_reduction(connection, request, market=market, now=now))
            if results and record_evidence is not None:
                record_evidence(connection, market, now, {"fills": (), "reductions": tuple(results)})
            return tuple(results)


class IsolatedPlanRuntime(CanonicalPlanRuntime):
    """Disposable-database composition retained for ARCH004-007 evidence."""

    def __init__(
        self,
        engine: Engine,
        *,
        read_facts: Callable[[Connection, RecordedAt], ExecutionFacts],
        verify_specialists: Callable[[Connection, FullTradeIntent], bool] | None = None,
    ) -> None:
        if not engine.url.database or not engine.url.database.startswith(
            ("fao_arch004_shadow_", "fao_arch005_shadow_", "fao_arch006_shadow_", "fao_arch007_shadow_")
        ):
            raise ValueError(
                "ARCH004 runtime requires an explicitly disposable fao_arch004_shadow_ or fao_arch005_shadow_ / fao_arch006_shadow_ database"
            )
        super().__init__(engine, read_facts=read_facts, verify_specialists=verify_specialists)


class BoundPlanRuntime(CanonicalPlanRuntime):
    """Explicit installed producer composition; registration never grants authority."""

    authoritative_clock = True

    def __init__(
        self,
        engine: Engine,
        *,
        account_id: object,
        decision_scope: str,
        config_version: str,
        read_facts: Callable[[Connection, RecordedAt], ExecutionFacts],
        quote_path: QuoteReviewPath | None = None,
    ) -> None:
        with engine.connect() as c:
            binding = (
                c.execute(
                    text(
                        "SELECT producer_id,config_version FROM fao.arch_producer_binding WHERE account_id=:account AND decision_scope=:scope"
                    ),
                    {"account": account_id, "scope": decision_scope},
                )
                .mappings()
                .one_or_none()
            )
        if binding is None or binding["producer_id"] != "internal-main" or binding["config_version"] != config_version:
            raise ValueError("EXACT_INTERNAL_PRODUCER_CONFIG_REQUIRED")
        super().__init__(engine, read_facts=read_facts, quote_path=quote_path)


class CanonicalExecutionFactsReader:
    """Read current SQL authority/risk/health and the service's latest Q4 port.

    Configuration supplies governed domain objects and qualified run versions.
    A changed SQL version/hash fails closed until the owner installs matching
    configuration. No Agent can mint, extend or refresh those authorities.
    market_reader is the existing owner Q4 reader, never an LLM call.
    """

    def __init__(
        self,
        *,
        market_reader: Callable[[Connection, RecordedAt], MarketSnapshot],
        mandate: SimulationAutonomyMandate,
        binding: AutonomyModeBinding,
        constitution: RiskConstitution,
        qualified_run_versions: frozenset[str],
    ) -> None:
        self.market_reader = market_reader
        self.mandate = mandate
        self.binding = binding
        self.constitution = constitution
        self.qualified_run_versions = qualified_run_versions

    def __call__(self, connection: Connection, now: RecordedAt) -> ExecutionFacts:
        mandate = (
            connection.execute(
                text("""SELECT * FROM fao.simulation_autonomy_mandate
            WHERE mandate_id=:id ORDER BY version DESC LIMIT 1 FOR SHARE"""),
                {"id": self.mandate.mandate_id.value},
            )
            .mappings()
            .one_or_none()
        )
        binding = (
            connection.execute(
                text("""SELECT * FROM fao.autonomy_mode_binding
            WHERE binding_id=:id ORDER BY version DESC LIMIT 1 FOR SHARE"""),
                {"id": self.binding.binding_id.value},
            )
            .mappings()
            .one_or_none()
        )
        risk = (
            connection.execute(
                text("SELECT * FROM fao.risk_budget_authority WHERE account_id=:account FOR SHARE"),
                {"account": self.mandate.scope.simulation_account_id.value},
            )
            .mappings()
            .one_or_none()
        )
        if (
            mandate is None
            or mandate["version"] != self.mandate.version
            or mandate["authority_sha256"] != self.mandate.authorization_hash
            or mandate["status"] != "ACTIVE"
            or binding is None
            or binding["version"] != self.binding.version
            or binding["binding_sha256"] != self.binding.binding_hash
            or binding["binding_status"] != "ACTIVE"
            or binding["mode"] != "AUTONOMOUS_SIMULATION"
            or risk is None
            or risk["constitution_ref"] != self.constitution.ref
            or risk["constitution_version"] != self.constitution.version
            or risk["constitution_sha256"] != self.constitution.content_hash
        ):
            raise ValueError("current canonical authority or risk configuration differs")
        health = (
            connection.execute(
                text("""SELECT permits,recorded_at,valid_until_at FROM fao.autonomy_health_permit
            WHERE account_id=:account AND environment_policy_ref='environment://simulation-only'"""),
                {"account": self.mandate.scope.simulation_account_id.value},
            )
            .mappings()
            .one_or_none()
        )
        health_permits = bool(
            health and health["permits"] and health["recorded_at"] <= now.value < health["valid_until_at"]
        )
        market = self.market_reader(connection, now)
        return ExecutionFacts(
            market,
            self.mandate,
            self.binding,
            self.constitution,
            self.binding.run_versions_hash in self.qualified_run_versions,
            health_permits,
            market.trading_date_resolution.session_name,
            RecordedAt.from_datetime(health["valid_until_at"]) if health_permits and health is not None else None,
        )
