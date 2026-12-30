"""Transaction-bound local futures simulation. No external order connector.

The caller supplies a SQLAlchemy Connection inside ``engine.begin()``. Every
mutating method locks the singleton account row, and event consumption, fills,
positions, cash/ledger and the cursor commit in that same transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Mapping, cast

from sqlalchemy import Connection, text

from futures_agent_os.adapters.tqsdk_owner_gate import (
    GROK_SIM_STRATEGY_VERSION,
    OwnerPlanPolicy,
    OwnerPlanResult,
    owner_materialize_trade_plan,
)
from futures_agent_os.agent_orchestration import StrategyAgentResult
from futures_agent_os.decision import Fill, Order, OrderStatus, TradeDirection, TradePlan
from futures_agent_os.decision.postgres_repository import PostgresAutonomyRepository
from futures_agent_os.decision.submit_trade_plan import SubmitTradePlanService
from futures_agent_os.execution_simulation import L1Bar
from futures_agent_os.execution_simulation.fill_model import FillOrderType, L1FillModel
from futures_agent_os.portfolio_risk import RiskConstitution, RiskEngine
from futures_agent_os.reference_market_data import (
    ContractRuleResolver,
    MarketSnapshot,
    SessionPhase,
    SnapshotPurpose,
    TradingDateService,
)
from futures_agent_os.reference_market_data.market_snapshots import _observation_content_sha256
from futures_agent_os.reference_market_data.contract_rules import ContractFee, FeeBasis
from futures_agent_os.reference_market_data.contract_rules import contract_rule_content_sha256
from futures_agent_os.shared_kernel import EntityId, Failure, RecordedAt, TradingDate, canonical_sha256


@dataclass(frozen=True, slots=True)
class ContinuousSimulationConfig:
    initial_cash: Decimal = Decimal("1000000")
    maximum_single_loss_ratio: Decimal = Decimal("0.001")
    maximum_daily_loss_ratio: Decimal = Decimal("0.01")
    maximum_distinct_contracts: int = 2
    maximum_lots_per_contract: Decimal = Decimal("1")
    version: int = 1

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, Decimal) or not value.is_finite() or value <= 0
            for value in (
                self.initial_cash,
                self.maximum_single_loss_ratio,
                self.maximum_daily_loss_ratio,
                self.maximum_lots_per_contract,
            )
        ):
            raise ValueError("simulation budget values must be positive finite decimals")
        if self.maximum_single_loss_ratio > 1 or self.maximum_daily_loss_ratio > 1:
            raise ValueError("simulation loss ratios must not exceed one")
        if self.maximum_distinct_contracts < 1 or self.version < 1:
            raise ValueError("simulation config requires positive contract limit and version")

    def payload(self) -> dict[str, str | int]:
        return {
            "initial_cash": str(self.initial_cash),
            "maximum_single_loss_ratio": str(self.maximum_single_loss_ratio),
            "maximum_daily_loss_ratio": str(self.maximum_daily_loss_ratio),
            "maximum_distinct_contracts": self.maximum_distinct_contracts,
            "maximum_lots_per_contract": str(self.maximum_lots_per_contract),
            "version": self.version,
        }


@dataclass(frozen=True, slots=True)
class ContinuousSimulationState:
    account_id: EntityId
    initial_cash: Decimal
    cash: Decimal
    realized_pnl: Decimal
    fees: Decimal
    margin: Decimal
    positions: tuple[tuple[str, Decimal, Decimal, Decimal], ...]  # contract, qty, basis, multiplier
    pending_orders: int

    @property
    def conservation_residual(self) -> Decimal:
        return self.cash - (self.initial_cash + self.realized_pnl - self.fees)


class DailyPriceLimitConflict(ValueError):
    """A second quote disagrees with the first immutable daily limit fact."""

    def __init__(self, snapshot: MarketSnapshot, accepted_fact_sha256: str) -> None:
        super().__init__("same-day exact-contract price limits conflict with persisted first quote")
        self.snapshot = snapshot
        self.accepted_fact_sha256 = accepted_fact_sha256


class PersistentSimulation:
    """Local business-owner SQL client, never callable with Agent DB grants."""

    def initialize(
        self,
        connection: Connection,
        account_id: EntityId,
        now: RecordedAt,
        config: ContinuousSimulationConfig = ContinuousSimulationConfig(),
    ) -> ContinuousSimulationState:
        if account_id.namespace != "simulation_account":
            raise ValueError("account id must be a simulation_account")
        payload = config.payload()
        existing = (
            connection.execute(
                text("SELECT account_id,config_sha256 FROM fao.grok_simulation_account WHERE singleton FOR UPDATE")
            )
            .mappings()
            .first()
        )
        if existing is not None:
            if existing["account_id"] != account_id.value or existing["config_sha256"] != canonical_sha256(payload):
                raise ValueError("fixed simulation account/config already initialized; re-funding denied")
            return self.state(connection)
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_account
            (singleton,account_id,initial_cash,cash,config,config_sha256,created_at,updated_at)
            VALUES (TRUE,:id,:initial,:initial,CAST(:config AS jsonb),:sha,:now,:now)
            ON CONFLICT (singleton) DO NOTHING"""),
            {
                "id": account_id.value,
                "initial": config.initial_cash,
                "config": _json(payload),
                "sha": canonical_sha256(payload),
                "now": now.value,
            },
        )
        return self.initialize_existing(connection, account_id, config)

    def initialize_existing(
        self,
        connection: Connection,
        account_id: EntityId,
        config: ContinuousSimulationConfig,
    ) -> ContinuousSimulationState:
        row = self._account(connection)
        if row["account_id"] != account_id.value or row["config_sha256"] != canonical_sha256(config.payload()):
            raise ValueError("fixed simulation account/config already initialized; re-funding denied")
        return self.state(connection)

    def state(self, connection: Connection) -> ContinuousSimulationState:
        row = self._account(connection)
        lots = (
            connection.execute(
                text("""SELECT instrument, quantity, average_price, multiplier, margin
            FROM fao.grok_simulation_lot WHERE account_id=:id ORDER BY opened_at,lot_id"""),
                {"id": row["account_id"]},
            )
            .mappings()
            .all()
        )
        pending = connection.execute(
            text("""SELECT count(*) FROM fao.grok_simulation_order
            WHERE account_id=:id AND source_ref='local-simulation:grok-002'
            AND status IN ('WORKING','PARTIALLY_FILLED')"""),
            {"id": row["account_id"]},
        ).scalar_one()
        state = ContinuousSimulationState(
            EntityId("simulation_account", row["account_id"]),
            row["initial_cash"],
            row["cash"],
            row["realized_pnl"],
            row["fees"],
            sum((lot["margin"] for lot in lots), Decimal(0)),
            tuple((lot["instrument"], lot["quantity"], lot["average_price"], lot["multiplier"]) for lot in lots),
            pending,
        )
        if state.conservation_residual != 0:
            raise ValueError("simulation account violates cash conservation")
        totals = (
            connection.execute(
                text("""SELECT
            coalesce(sum(amount),0) AS delta,
            coalesce(sum(amount) FILTER (WHERE entry_type='REALIZED_PNL'),0) AS pnl,
            coalesce(sum(amount) FILTER (WHERE entry_type='FEE'),0) AS neg_fees
            FROM fao.grok_simulation_ledger WHERE account_id=:account"""),
                {"account": row["account_id"]},
            )
            .mappings()
            .one()
        )
        if (
            totals["delta"] != state.cash - state.initial_cash
            or totals["pnl"] != state.realized_pnl
            or totals["neg_fees"] != -state.fees
        ):
            raise ValueError("simulation account and durable ledger disagree")
        return state

    def accept_proposal(
        self,
        connection: Connection,
        *,
        request_key: str,
        proposal: StrategyAgentResult | TradePlan,
        snapshot: MarketSnapshot,
        constitution: RiskConstitution,
        now: RecordedAt,
        strategy_version: str | None = None,
        research_baseline_ref: str | None = None,
        producer_claim: dict[str, Any] | None = None,
    ) -> Order | None:
        """Owner re-materializes proposal; only an eligible fresh snapshot may create an order."""
        # Serialize every order admission, including direct owner calls, with
        # the service stop guard before touching the account or order tables.
        control = (
            connection.execute(
                text("SELECT paused,stop_token FROM fao.grok_operator_control WHERE singleton FOR UPDATE")
            )
            .mappings()
            .one_or_none()
        )
        if control is not None and control["stop_token"] is not None:
            raise ValueError("service stop fence blocks new simulation risk")
        if not request_key or not isinstance(request_key, str):
            raise ValueError("acceptance requires a stable request key")
        if not isinstance(snapshot, MarketSnapshot):
            raise TypeError("acceptance requires a typed snapshot")
        legacy = cast(StrategyAgentResult, proposal)
        authorized_order = None
        full_plan = proposal if isinstance(proposal, TradePlan) else None
        if full_plan is not None:
            completed = PostgresAutonomyRepository().load_completed_submission(
                connection,
                plan_id=full_plan.plan_id.value,
                plan_version=full_plan.version,
                plan_sha256=full_plan.plan_hash,
            )
            if completed is None:
                raise ValueError("full TradePlan requires the durable canonical submission chain")
            authorized_order = SubmitTradePlanService._recovered_order(completed.order_payload)
            if (
                authorized_order.quantity != full_plan.quantity
                or full_plan.snapshot_ref != "sha256:" + snapshot.expected_content_sha256
            ):
                raise ValueError("authorized plan differs from execution facts")
        elif not isinstance(proposal, StrategyAgentResult) or not isinstance(snapshot, MarketSnapshot):
            raise TypeError("acceptance requires a typed proposal and snapshot")
        if full_plan is not None:
            if strategy_version is not None or research_baseline_ref is not None:
                raise ValueError("canonical plan cannot claim legacy Bot lineage")
        elif legacy.draft is not None:
            if strategy_version != GROK_SIM_STRATEGY_VERSION:
                raise ValueError("Bot direction draft requires the code-approved simulation strategy version")
        elif strategy_version is not None or research_baseline_ref is not None:
            raise ValueError("legacy candidate cannot claim Bot strategy or research lineage")
        if research_baseline_ref is not None and not isinstance(research_baseline_ref, str):
            raise TypeError("research baseline reference must be a string")
        digest_input: dict[str, Any] = {
            "proposal": full_plan.plan_hash if full_plan else legacy.content_sha256(),
            "snapshot": snapshot.expected_content_sha256,
        }
        if strategy_version is not None or research_baseline_ref is not None:
            digest_input.update(strategy_version=strategy_version, research_baseline_ref=research_baseline_ref)
        digest = canonical_sha256(digest_input)
        row = self._account(connection)
        previous = (
            connection.execute(
                text("SELECT * FROM fao.grok_simulation_decision WHERE request_key=:key"), {"key": request_key}
            )
            .mappings()
            .first()
        )
        if previous is not None:
            if previous["request_sha256"] != digest:
                raise ValueError("request key reused with different proposal content")
            if previous["order_id"] is None:
                return None
            prior_order = (
                connection.execute(
                    text("SELECT * FROM fao.grok_simulation_order WHERE order_id=:id"), {"id": previous["order_id"]}
                )
                .mappings()
                .one()
            )
            return _order(cast(Any, prior_order))
        if (
            control is not None
            and control["paused"]
            and (
                full_plan is not None
                or legacy.draft is not None
                or legacy.candidate is None
                or legacy.candidate.decision.value == "TRADE"
            )
        ):
            raise ValueError("simulation pause blocks new opening")
        if research_baseline_ref is not None:
            baseline = (
                connection.execute(
                    text("""SELECT instrument,state,activation_allowed,registered_at
                        FROM fao.grok_learning_strategy_baseline WHERE strategy_ref=:ref"""),
                    {"ref": research_baseline_ref},
                )
                .mappings()
                .one_or_none()
            )
            if (
                baseline is None
                or baseline["instrument"] != snapshot.rule_resolution.rule.instrument.reference_id
                or baseline["state"] != "REGISTERED_RESEARCH_ONLY"
                or baseline["activation_allowed"]
                or baseline["registered_at"] > snapshot.as_of.value
            ):
                raise ValueError("research baseline must predate the snapshot and match its exact contract")
        self._eligible(snapshot, now)
        if proposal.expires_at.value <= now.value:
            raise ValueError("proposal has expired before owner acceptance")
        account_id = EntityId("simulation_account", row["account_id"])
        if full_plan is None:
            from futures_agent_os.decision.producer_fence import require_producer, LEGACY_PRODUCER

            if producer_claim is None:
                queued = (
                    connection.execute(
                        text("SELECT producer_claim FROM fao.grok_operator_command WHERE request_id=:key"),
                        {"key": request_key},
                    )
                    .mappings()
                    .one_or_none()
                )
                producer_claim = queued["producer_claim"] if queued else None
            require_producer(
                connection,
                account_id.value,
                strategy_version or OwnerPlanPolicy().strategy_ref,
                producer_claim,
                route=LEGACY_PRODUCER,
            )
        owner = (
            OwnerPlanResult(full_plan, "CANONICAL_AUTHORIZED_PLAN", full_plan.plan_hash, full_plan.snapshot_ref)
            if full_plan
            else owner_materialize_trade_plan(
                legacy,
                snapshot,
                account_id=account_id,
                now=now,
                policy=OwnerPlanPolicy(strategy_ref=strategy_version)
                if strategy_version is not None
                else OwnerPlanPolicy(),
            )
        )
        if owner.plan is None:
            _cancel_expired_orders(connection, row["account_id"], now)
            self._record_decision(
                connection,
                request_key,
                digest,
                snapshot,
                now,
                legacy.candidate.decision.value if legacy.candidate else "DEFER",
                None,
            )
            return None
        plan = owner.plan
        from futures_agent_os.decision.producer_fence import require_producer, INTERNAL_PRODUCER, LEGACY_PRODUCER

        if producer_claim is None and full_plan is None:
            queued = (
                connection.execute(
                    text("SELECT producer_claim FROM fao.grok_operator_command WHERE request_id=:key"),
                    {"key": request_key},
                )
                .mappings()
                .one_or_none()
            )
            producer_claim = queued["producer_claim"] if queued else None
        require_producer(
            connection,
            account_id.value,
            plan.strategy_ref,
            producer_claim,
            route=INTERNAL_PRODUCER if full_plan else LEGACY_PRODUCER,
        )
        if plan.expires_at.value <= now.value:
            raise ValueError("proposal expired")
        rule = snapshot.rule_resolution.rule
        multiplier = Decimal(str(rule.multiplier.amount))
        if plan.instrument != rule.instrument.reference_id or plan.quantity > Decimal(
            str(rule.limits.max_daily_open_quantity.amount)
        ):
            raise ValueError("owner plan violates exact contract rule")
        trading_date = snapshot.trading_date_resolution.trading_date.value
        if not rule.offset_rules.open_allowed:
            raise ValueError("contract rule forbids opening")
        context = snapshot.dynamic_price_limit_context
        if context is not None and not context.economic_rule.offset_rules.open_allowed:
            grant = context.simulation_open_grant
            if (
                grant is None
                or not grant.active_at(plan.instrument, snapshot.as_of)
                or not grant.active_at(plan.instrument, now)
                or plan.quantity > grant.max_per_proposal
            ):
                raise ValueError("local simulation OPEN grant is absent or not yet visible")
        if trading_date > rule.last_trading_date.value:
            raise ValueError("contract is beyond its last trading date")
        if trading_date >= rule.delivery_restrictions.close_only_from.value:
            raise ValueError("contract is close-only on this trading date")
        if trading_date >= rule.delivery_restrictions.new_open_forbidden_from.value:
            raise ValueError("contract forbids new opening on this trading date")
        if snapshot.dynamic_price_limit_context is not None:
            fact = snapshot.dynamic_price_limit_context.fact
            conflicted = connection.execute(
                text("""SELECT EXISTS(SELECT 1 FROM fao.grok_daily_price_limit_conflict
                WHERE instrument=:instrument AND trading_date=:date)"""),
                {"instrument": fact.instrument, "date": fact.trading_date.value},
            ).scalar_one()
            if conflicted:
                raise ValueError("dynamic daily limit conflict blocks new opening")
            durable = connection.execute(
                text("""SELECT fact_sha256 FROM fao.grok_daily_price_limit
                WHERE instrument=:instrument AND trading_date=:date"""),
                {"instrument": fact.instrument, "date": fact.trading_date.value},
            ).scalar_one_or_none()
            if durable != fact.content_sha256:
                raise ValueError("dynamic daily limit fact was not durably consumed")
        _require_next_session_protection(snapshot)
        _cancel_expired_orders(connection, row["account_id"], now)
        cfg = row["config"]
        lots = (
            connection.execute(
                text("SELECT instrument,quantity,margin FROM fao.grok_simulation_lot WHERE account_id=:id"),
                {"id": row["account_id"]},
            )
            .mappings()
            .all()
        )
        pending = (
            connection.execute(
                text("""SELECT instrument,quantity,filled_quantity,reserved_margin FROM fao.grok_simulation_order
            WHERE account_id=:id AND source_ref='local-simulation:grok-002'
            AND status IN ('WORKING','PARTIALLY_FILLED')"""),
                {"id": row["account_id"]},
            )
            .mappings()
            .all()
        )
        active = {lot["instrument"] for lot in lots} | {item["instrument"] for item in pending}
        if len(active | {plan.instrument}) > int(cfg["maximum_distinct_contracts"]):
            raise ValueError("maximum simultaneous contracts exceeded")
        exposure = sum((lot["quantity"] for lot in lots if lot["instrument"] == plan.instrument), Decimal(0))
        exposure += sum(
            (item["quantity"] - item["filled_quantity"] for item in pending if item["instrument"] == plan.instrument),
            Decimal(0),
        )
        if exposure + plan.quantity > Decimal(str(cfg["maximum_lots_per_contract"])):
            raise ValueError("maximum lots per contract exceeded")
        if context is not None and not context.economic_rule.offset_rules.open_allowed:
            assert context.simulation_open_grant is not None
            if exposure + plan.quantity > context.simulation_open_grant.max_concurrent:
                raise ValueError("local simulation OPEN grant concurrent lot cap exceeded")
        equity = self._equity(connection, row, snapshot, now)
        if equity is None:
            raise ValueError("fresh complete account equity is unavailable")
        self._roll_day(connection, row, snapshot)
        if plan.protection.max_loss > equity["equity"] * Decimal(str(cfg["maximum_single_loss_ratio"])):
            raise ValueError("single trade loss budget exceeded")
        if row["daily_start_equity"] is None:
            raise ValueError("daily start equity is unavailable")
        daily_drawdown = max(Decimal(0), row["daily_start_equity"] - equity["equity"])
        if daily_drawdown >= row["daily_start_equity"] * Decimal(str(cfg["maximum_daily_loss_ratio"])):
            raise ValueError("daily loss budget exceeded")
        estimated_margin = plan.entry_price * plan.quantity * multiplier * Decimal(str(rule.margin.initial_ratio.value))
        open_basis, open_value = _fee_parts(rule.fees.open_fee)
        estimated_fee = _fee(open_basis, open_value, plan.quantity, plan.entry_price, multiplier)
        used_margin = sum((lot["margin"] for lot in lots), Decimal(0))
        pending_margin = sum(
            (
                item["reserved_margin"] * (item["quantity"] - item["filled_quantity"]) / item["quantity"]
                for item in pending
            ),
            Decimal(0),
        )
        if row["cash"] - used_margin - pending_margin < estimated_margin + estimated_fee:
            raise ValueError("insufficient available cash for margin")
        decision = RiskEngine(constitution).decide(
            plan,
            decision_id=EntityId.deterministic("risk_decision", f"grok:{plan.plan_hash}"),
            now=now,
            data_quality=Decimal("1"),
            current_margin=used_margin + pending_margin,
            contract_multiplier=multiplier if full_plan else Decimal("1"),
            contract_margin_ratio=Decimal(str(rule.margin.initial_ratio.value)) if full_plan else None,
            daily_drawdown=daily_drawdown,
        )
        if decision.outcome.value not in ("APPROVE", "MODIFY") or decision.approved_quantity != plan.quantity:
            raise ValueError("owner risk engine did not approve exact quantity")
        order = authorized_order or Order(
            EntityId.deterministic("order", f"grok:{request_key}"),
            EntityId.deterministic("execution_plan", f"grok:{plan.plan_hash}"),
            plan.instrument,
            plan.direction,
            plan.quantity,
            OrderStatus.WORKING,
            created_at=now,
            source_ref="local-simulation:grok-002",
        )
        close_basis, close_value = _fee_parts(rule.fees.close_fee)
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_order
            (order_id,account_id,request_key,request_sha256,plan_id,plan_sha256,instrument,direction,
             quantity,reserved_margin,multiplier,margin_ratio,fee_basis,fee_value,close_fee_basis,close_fee_value,
             stop_price,approved_loss_cap,risk_policy_ref,risk_policy_version,risk_policy_sha256,
             accepted_at,expires_at,status,rule_id,rule_version,snapshot_sha256,source_ref)
            VALUES (:id,:account,:key,:digest,:plan,:plan_hash,:instrument,:direction,:quantity,:reserved_margin,
             :multiplier,:margin_ratio,:fee_basis,:fee_value,:close_basis,:close_value,:stop,:loss_cap,
             :risk_ref,:risk_version,:risk_sha,:accepted,:expires,
             'WORKING',:rule,:version,:snapshot,:source)"""),
            {
                "id": order.order_id.value,
                "account": account_id.value,
                "key": request_key,
                "digest": digest,
                "reserved_margin": estimated_margin + estimated_fee,
                "plan": plan.plan_id.value,
                "plan_hash": plan.plan_hash,
                "instrument": order.instrument,
                "direction": order.direction.value,
                "quantity": order.quantity,
                "multiplier": multiplier,
                "margin_ratio": Decimal(str(rule.margin.initial_ratio.value)),
                "fee_basis": open_basis,
                "fee_value": open_value,
                "close_basis": close_basis,
                "close_value": close_value,
                "stop": plan.protection.stop_price,
                "loss_cap": min(
                    equity["equity"] * Decimal(str(cfg["maximum_single_loss_ratio"])), constitution.max_single_loss
                ),
                "accepted": now.value,
                "expires": plan.expires_at.value,
                "rule": rule.rule_id.value,
                "risk_ref": constitution.ref,
                "risk_version": constitution.version,
                "risk_sha": constitution.content_hash,
                "version": rule.version,
                "snapshot": snapshot.expected_content_sha256,
                "source": "local-simulation:grok-002",
            },
        )
        connection.execute(
            text(
                "UPDATE fao.grok_simulation_order SET execution_plan_id=:execution,producer_claim=CAST(:claim AS jsonb) WHERE order_id=:id"
            ),
            {
                "execution": order.execution_plan_id.value,
                "id": order.order_id.value,
                "claim": _json(producer_claim) if producer_claim is not None else None,
            },
        )
        self._record_decision(
            connection,
            request_key,
            digest,
            snapshot,
            now,
            "TRADE",
            order.order_id,
            proposal_direction=plan.direction.value if strategy_version is not None else None,
            strategy_version=strategy_version,
            research_baseline_ref=research_baseline_ref,
        )
        return order

    @staticmethod
    def _record_decision(
        connection: Connection,
        request_key: str,
        digest: str,
        snapshot: MarketSnapshot,
        now: RecordedAt,
        decision: str,
        order_id: EntityId | None,
        proposal_direction: str | None = None,
        strategy_version: str | None = None,
        research_baseline_ref: str | None = None,
    ) -> None:
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_decision
            (request_key,request_sha256,snapshot_sha256,decision,order_id,accepted_at,
             proposal_direction,strategy_version,research_baseline_ref)
            VALUES (:key,:sha,:snapshot,:decision,:order,:now,:direction,:strategy,:baseline)"""),
            {
                "key": request_key,
                "sha": digest,
                "snapshot": snapshot.expected_content_sha256,
                "decision": decision,
                "order": order_id.value if order_id else None,
                "now": now.value,
                "direction": proposal_direction,
                "strategy": strategy_version,
                "baseline": research_baseline_ref,
            },
        )

    def consume_snapshot(
        self,
        connection: Connection,
        snapshot: MarketSnapshot,
        now: RecordedAt,
    ) -> tuple[Fill, ...]:
        """Consume one real Q4 snapshot; crash/retry cannot split cursor from facts."""
        control = (
            connection.execute(
                text("SELECT paused,stop_token FROM fao.grok_operator_control WHERE singleton FOR UPDATE")
            )
            .mappings()
            .one_or_none()
        )
        opening_paused = control is not None and (control["paused"] or control["stop_token"] is not None)
        self._eligible(snapshot, snapshot.as_of)
        if now.value < snapshot.as_of.value:
            raise ValueError("processing cannot precede snapshot availability")
        account = self._account(connection)
        quote = snapshot.active_observations[-1]
        instrument = quote.reference.reference_id
        if instrument != snapshot.rule_resolution.rule.instrument.reference_id:
            raise ValueError("snapshot quote must refer to its exact contract")
        existing = connection.execute(
            text("SELECT snapshot_sha256 FROM fao.grok_simulation_market_event WHERE snapshot_id=:id"),
            {"id": snapshot.snapshot_id.value},
        ).scalar_one_or_none()
        if existing is not None:
            if existing != snapshot.expected_content_sha256:
                raise ValueError("snapshot identity reused with different content")
            return ()
        prior_observation = connection.execute(
            text("SELECT observation_sha256 FROM fao.grok_simulation_market_event WHERE observation_id=:id"),
            {"id": quote.observation_id.value},
        ).scalar_one_or_none()
        if prior_observation is not None:
            if prior_observation != _observation_content_sha256(quote):
                raise ValueError("observation identity reused with different content")
            return ()
        if quote.bid_price is None or quote.ask_price is None or quote.bid_size is None or quote.ask_size is None:
            raise ValueError("execution snapshot lacks two-sided quote")
        last_event = connection.execute(
            text("""SELECT max(event_time) FROM fao.grok_simulation_market_event
            WHERE instrument=:instrument AND status='CONSUMED'"""),
            {"instrument": instrument},
        ).scalar_one()
        if now.value - snapshot.as_of.value > timedelta(seconds=30):
            status, reason = "SKIPPED_STALE", "SNAPSHOT_EXPIRED_BEFORE_PROCESSING"
        elif last_event is not None and quote.event_time.value <= last_event:
            status, reason = "SKIPPED_OUT_OF_ORDER", "SOURCE_EVENT_NOT_NEWER_THAN_CURSOR"
        else:
            status, reason = "CONSUMED", "QUALIFIED_EXECUTION_QUOTE"
            self._persist_dynamic_daily_limit(connection, snapshot)
            self._roll_day(connection, account, snapshot)
        # All orders/positions must have been created strictly before source observation.
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_market_event
            (snapshot_id,snapshot_sha256,observation_id,observation_sha256,instrument,event_time,available_time,processed_at,source_ref,status,reason)
            VALUES (:id,:sha,:observation,:observation_sha,:instrument,:event,:available,:processed,:source,:status,:reason)"""),
            {
                "id": snapshot.snapshot_id.value,
                "sha": snapshot.expected_content_sha256,
                "observation": quote.observation_id.value,
                "observation_sha": _observation_content_sha256(quote),
                "instrument": instrument,
                "event": quote.event_time.value,
                "available": quote.available_time.value,
                "processed": now.value,
                "source": quote.source.source_ref,
                "status": status,
                "reason": reason,
            },
        )
        if status != "CONSUMED":
            return ()
        self._record_market_mark(connection, snapshot)
        fills: list[Fill] = []
        available_by_side = {
            TradeDirection.LONG: Decimal(str(quote.ask_size.amount)),
            TradeDirection.SHORT: Decimal(str(quote.bid_size.amount)),
        }
        # Positions existing before this event are protected even while Bot is offline.
        lots = (
            connection.execute(
                text("""SELECT * FROM fao.grok_simulation_lot
            WHERE account_id=:account AND instrument=:instrument AND opened_at < :event AND opened_at < :available
            ORDER BY opened_at,lot_id"""),
                {
                    "account": account["account_id"],
                    "instrument": instrument,
                    "event": quote.event_time.value,
                    "available": quote.available_time.value,
                },
            )
            .mappings()
            .all()
        )
        for lot in lots:
            side = TradeDirection.SHORT if lot["direction"] == "LONG" else TradeDirection.LONG
            market_price, _ = _quote(snapshot, side)
            available = available_by_side[side]
            origin = (
                connection.execute(
                    text("""SELECT * FROM fao.grok_simulation_order
                WHERE order_id=(SELECT order_id FROM fao.grok_simulation_fill WHERE fill_id=:fill)"""),
                    {"fill": lot["source_fill_id"]},
                )
                .mappings()
                .one()
            )
            stopped = (lot["direction"] == "LONG" and market_price <= lot["stop_price"]) or (
                lot["direction"] == "SHORT" and market_price >= lot["stop_price"]
            )
            timed_out = origin["time_limit_at"] is not None and now.value >= origin["time_limit_at"]
            profit_exit = origin["take_profit_price"] is not None and (
                (lot["direction"] == "LONG" and market_price >= origin["take_profit_price"])
                or (lot["direction"] == "SHORT" and market_price <= origin["take_profit_price"])
            )
            requested_target = lot["exit_target_quantity"]
            reducing = requested_target is not None and requested_target < lot["quantity"]
            if not (stopped or timed_out or profit_exit or reducing):
                continue
            # Exiting a plan also cancels its remaining OPEN, so this quote
            # cannot reduce a lot and then refill the invalidated plan.
            cancellation_reason = (
                "HARD_STOP_CANCELS_REMAINING_OPEN"
                if stopped
                else "TIME_EXIT_CANCELS_REMAINING_OPEN"
                if timed_out
                else "TAKE_PROFIT_CANCELS_REMAINING_OPEN"
                if profit_exit
                else "RISK_REDUCTION_CANCELS_REMAINING_OPEN"
            )
            connection.execute(
                text("""UPDATE fao.grok_simulation_order SET
                status='CANCELLED',cancel_reason=:reason
                WHERE order_id=:id AND status IN ('WORKING','PARTIALLY_FILLED')"""),
                {"reason": cancellation_reason, "id": origin["order_id"]},
            )
            close_quantity = (
                lot["quantity"] if stopped or timed_out or profit_exit else lot["quantity"] - requested_target
            )
            current_rule = snapshot.rule_resolution.rule
            if (
                not current_rule.offset_rules.close_allowed
                or Decimal(str(current_rule.multiplier.amount)) != lot["multiplier"]
            ):
                raise ValueError("protection requires matching current contract rules")
            close_today = lot["trading_date"] == snapshot.trading_date_resolution.trading_date.value
            if close_today and not current_rule.offset_rules.close_today_allowed:
                # Retain the position and its protection pending a valid offset.
                continue
            close_basis, close_value = _fee_parts(
                current_rule.fees.close_today_fee if close_today else current_rule.fees.close_fee
            )
            close_order = Order(
                EntityId.deterministic("order", f"close:{lot['lot_id']}:{snapshot.snapshot_id}"),
                EntityId.deterministic("execution_plan", f"close:{lot['lot_id']}:{snapshot.snapshot_id}"),
                instrument,
                side,
                close_quantity,
                OrderStatus.WORKING,
                created_at=now,
                source_ref="local-simulation:protection",
            )
            result = L1FillModel().simulate(
                close_order,
                _bar(market_price, available, snapshot),
                order_type=FillOrderType.STOP if stopped else FillOrderType.MARKET,
                stop_price=lot["stop_price"] if stopped else None,
            )
            if result.price is None or result.filled_quantity <= 0:
                continue
            fee = _fee(close_basis, close_value, result.filled_quantity, result.price, lot["multiplier"])
            fill = Fill(
                EntityId.deterministic("fill", f"stop:{lot['lot_id']}:{snapshot.snapshot_id}"),
                close_order.order_id,
                instrument,
                side,
                result.filled_quantity,
                result.price,
                fee,
                now,
                source_ref="local-simulation:protection",
            )
            # Store the deterministic reducing order and its fill in the same transaction.
            connection.execute(
                text("""INSERT INTO fao.grok_simulation_order
                (order_id,account_id,request_key,request_sha256,plan_id,plan_sha256,instrument,direction,
                quantity,filled_quantity,reserved_margin,multiplier,margin_ratio,fee_basis,fee_value,close_fee_basis,
                 close_fee_value,stop_price,approved_loss_cap,risk_policy_ref,risk_policy_version,risk_policy_sha256,
                 accepted_at,expires_at,status,rule_id,rule_version,snapshot_sha256,source_ref)
                VALUES (:id,:account,:key,:sha,:plan,:sha,:instrument,:direction,:quantity,:filled,0,
                        :multiplier,:margin,:fee_basis,:fee_value,:close_basis,:close_value,:stop,:loss_cap,
                        :risk_ref,:risk_version,:risk_sha,:accepted,:expires,:status,:rule,:version,:snapshot,:source)"""),
                {
                    "id": close_order.order_id.value,
                    "account": account["account_id"],
                    "key": f"protection:{lot['lot_id']}:{snapshot.snapshot_id}",
                    "sha": canonical_sha256({"lot": str(lot["lot_id"]), "snapshot": str(snapshot.snapshot_id)}),
                    "plan": origin["plan_id"],
                    "instrument": instrument,
                    "direction": side.value,
                    "quantity": result.filled_quantity,
                    "filled": result.filled_quantity,
                    "multiplier": lot["multiplier"],
                    "margin": origin["margin_ratio"],
                    "fee_basis": origin["fee_basis"],
                    "fee_value": origin["fee_value"],
                    "close_basis": close_basis,
                    "close_value": close_value,
                    "stop": lot["stop_price"],
                    "loss_cap": origin["approved_loss_cap"],
                    "risk_ref": origin["risk_policy_ref"],
                    "risk_version": origin["risk_policy_version"],
                    "risk_sha": origin["risk_policy_sha256"],
                    "accepted": lot["opened_at"],
                    "expires": now.value,
                    "status": "FILLED",
                    "rule": current_rule.rule_id.value,
                    "version": current_rule.version,
                    "snapshot": snapshot.expected_content_sha256,
                    "source": "local-simulation:protection",
                },
            )
            if reducing:
                connection.execute(
                    text("""UPDATE fao.grok_simulation_order SET reduction_request_key=(
                    SELECT request_key FROM fao.arch_risk_reduction WHERE outcome='VALIDATED'
                    AND request->>'position_id'=:position
                    AND (request->>'target_quantity')::numeric<:quantity
                    ORDER BY (request->>'expected_position_version')::integer DESC LIMIT 1)
                    WHERE order_id=:id"""),
                    {
                        "position": str(EntityId("position_lot", lot["lot_id"])),
                        "quantity": lot["quantity"],
                        "id": close_order.order_id.value,
                    },
                )
            pnl_sign = Decimal(1) if lot["direction"] == "LONG" else Decimal(-1)
            pnl = (fill.price - lot["average_price"]) * fill.quantity * pnl_sign * lot["multiplier"]
            self._record_fill(
                connection,
                fill,
                snapshot,
                {**dict(origin), "rule_id": current_rule.rule_id.value, "rule_version": current_rule.version},
                "L1_QUOTE_STOP_V1" if stopped else "L1_QUOTE_REDUCTION_V1",
                pnl,
            )
            available_by_side[side] -= fill.quantity
            if fill.quantity == lot["quantity"]:
                connection.execute(text("DELETE FROM fao.grok_simulation_lot WHERE lot_id=:id"), {"id": lot["lot_id"]})
            else:
                connection.execute(
                    text(
                        "UPDATE fao.grok_simulation_lot SET quantity=quantity-:quantity,margin=margin-:margin,position_version=position_version+1 WHERE lot_id=:id"
                    ),
                    {
                        "id": lot["lot_id"],
                        "quantity": fill.quantity,
                        "margin": lot["margin"] * fill.quantity / lot["quantity"],
                    },
                )
            fills.append(fill)
        orders = (
            connection.execute(
                text("""SELECT o.*, EXISTS (
                SELECT 1 FROM fao.arch_trade_intent i WHERE i.order_id=o.order_id
                AND i.outcome='RESOLVED' AND i.execution_facts->>'screened_quote_entry'='true'
            ) AS screened_quote_entry FROM fao.grok_simulation_order o WHERE o.account_id=:account
            AND o.instrument=:instrument AND o.status IN ('WORKING','PARTIALLY_FILLED')
            AND o.source_ref='local-simulation:grok-002'
            AND o.accepted_at < :event ORDER BY o.accepted_at,o.order_id"""),
                {"account": account["account_id"], "instrument": instrument, "event": quote.event_time.value},
            )
            .mappings()
            .all()
        )
        for row in orders:
            if opening_paused:
                connection.execute(
                    text("UPDATE fao.grok_simulation_order SET status='CANCELLED' WHERE order_id=:id"),
                    {"id": row["order_id"]},
                )
                continue
            if row["accepted_at"] >= quote.available_time.value:
                continue
            if (
                row["expires_at"] <= quote.event_time.value
                or row["expires_at"] <= quote.available_time.value
                or row["expires_at"] <= now.value
            ):
                connection.execute(
                    text("""UPDATE fao.grok_simulation_order SET status='CANCELLED',
                        cancel_reason=CASE WHEN :screened THEN 'QUOTE_REVIEW_EXPIRED' ELSE cancel_reason END
                        WHERE order_id=:id"""),
                    {"id": row["order_id"], "screened": row["screened_quote_entry"]},
                )
                continue
            context = snapshot.dynamic_price_limit_context
            if context is not None and not context.economic_rule.offset_rules.open_allowed:
                grant = context.simulation_open_grant
                if (
                    grant is None
                    or not grant.active_at(instrument, RecordedAt.from_datetime(quote.event_time.value))
                    or not grant.active_at(instrument, RecordedAt.from_datetime(quote.available_time.value))
                    or not grant.active_at(instrument, now)
                    or row["quantity"] > grant.max_per_proposal
                ):
                    connection.execute(
                        text("UPDATE fao.grok_simulation_order SET status='CANCELLED' WHERE order_id=:id"),
                        {"id": row["order_id"]},
                    )
                    continue
            direction = TradeDirection(row["direction"])
            if (
                row["rule_id"] != snapshot.rule_resolution.rule.rule_id.value
                or row["rule_version"] != snapshot.rule_resolution.rule.version
            ):
                connection.execute(
                    text("UPDATE fao.grok_simulation_order SET status='CANCELLED' WHERE order_id=:id"),
                    {"id": row["order_id"]},
                )
                continue
            current_account = self._account(connection)
            equity = self._equity(connection, current_account, snapshot, now)
            baseline = current_account["daily_start_equity"]
            if (
                equity is None
                or baseline is None
                or baseline - equity["equity"]
                >= baseline * Decimal(str(current_account["config"]["maximum_daily_loss_ratio"]))
            ):
                connection.execute(
                    text("UPDATE fao.grok_simulation_order SET status='CANCELLED' WHERE order_id=:id"),
                    {"id": row["order_id"]},
                )
                continue
            market_price, _ = _quote(snapshot, direction)
            available = available_by_side[direction]
            if row["screened_quote_entry"]:
                screened_cancel = _screened_entry_cancellation(
                    snapshot, direction, row["stop_price"], row["take_profit_price"], available
                )
                if screened_cancel:
                    connection.execute(
                        text("""UPDATE fao.grok_simulation_order SET status='CANCELLED',cancel_reason=:reason
                            WHERE order_id=:id"""),
                        {"id": row["order_id"], "reason": screened_cancel},
                    )
                    continue
            order = _order(cast(Any, row))
            result = L1FillModel().simulate(
                order, _bar(market_price, available, snapshot), order_type=FillOrderType.MARKET
            )
            if result.price is None or result.filled_quantity <= 0:
                continue
            used_margin = connection.execute(
                text("SELECT coalesce(sum(margin),0) FROM fao.grok_simulation_lot WHERE account_id=:account"),
                {"account": account["account_id"]},
            ).scalar_one()
            remaining_margin = connection.execute(
                text("""SELECT coalesce(sum(reserved_margin*(quantity-filled_quantity)/quantity),0)
                FROM fao.grok_simulation_order WHERE account_id=:account
                AND source_ref='local-simulation:grok-002' AND status IN ('WORKING','PARTIALLY_FILLED')
                AND order_id<>:id"""),
                {"account": account["account_id"], "id": row["order_id"]},
            ).scalar_one()
            current_cash = connection.execute(
                text("SELECT cash FROM fao.grok_simulation_account WHERE account_id=:account"),
                {"account": account["account_id"]},
            ).scalar_one()
            required_margin = result.price * result.filled_quantity * row["multiplier"] * row["margin_ratio"]
            fee = _fee(row["fee_basis"], row["fee_value"], result.filled_quantity, result.price, row["multiplier"])
            own_remaining = (
                row["reserved_margin"]
                * (row["quantity"] - row["filled_quantity"] - result.filled_quantity)
                / row["quantity"]
            )
            if direction is TradeDirection.LONG:
                stop_distance = result.price - row["stop_price"]
            else:
                stop_distance = row["stop_price"] - result.price
            actual_loss = stop_distance * row["quantity"] * row["multiplier"]
            config_cap = current_cash * Decimal(str(account["config"]["maximum_single_loss_ratio"]))
            if (
                (row["entry_lower"] is not None and market_price < row["entry_lower"])
                or (row["entry_upper"] is not None and market_price > row["entry_upper"])
                or stop_distance <= 0
                or actual_loss > min(row["approved_loss_cap"], config_cap)
                or current_cash - used_margin - remaining_margin - own_remaining < required_margin + fee
            ):
                connection.execute(
                    text("UPDATE fao.grok_simulation_order SET status='CANCELLED' WHERE order_id=:id"),
                    {"id": row["order_id"]},
                )
                continue
            fill = Fill(
                EntityId.deterministic("fill", f"open:{order.order_id}:{snapshot.snapshot_id}"),
                order.order_id,
                instrument,
                direction,
                result.filled_quantity,
                result.price,
                fee,
                now,
                source_ref="local-simulation:quote",
            )
            self._record_fill(connection, fill, snapshot, cast(Any, row), "L1_QUOTE_MARKET_V1", Decimal(0))
            connection.execute(
                text("""INSERT INTO fao.grok_simulation_lot
                (lot_id,account_id,source_fill_id,instrument,direction,quantity,average_price,
                 multiplier,margin,stop_price,opened_at,trading_date)
                VALUES (:lot,:account,:fill,:instrument,:direction,:quantity,:price,:multiplier,:margin,:stop,:now,:date)"""),
                {
                    "lot": EntityId.deterministic("position_lot", str(fill.fill_id)).value,
                    "account": account["account_id"],
                    "fill": fill.fill_id.value,
                    "instrument": fill.instrument,
                    "direction": fill.direction.value,
                    "quantity": fill.quantity,
                    "price": fill.price,
                    "multiplier": row["multiplier"],
                    "margin": fill.quantity * fill.price * row["multiplier"] * row["margin_ratio"],
                    "stop": row["stop_price"],
                    "now": now.value,
                    "date": snapshot.trading_date_resolution.trading_date.value,
                },
            )
            connection.execute(
                text("""UPDATE fao.grok_simulation_order SET
                filled_quantity=filled_quantity+:quantity,status=:status WHERE order_id=:id"""),
                {
                    "quantity": fill.quantity,
                    "status": result.reason == "FILLED" and "FILLED" or "PARTIALLY_FILLED",
                    "id": row["order_id"],
                },
            )
            fills.append(fill)
            available_by_side[direction] -= fill.quantity
        self._record_equity_mark(connection, account, snapshot, now)
        self.state(connection)  # Reconcile the complete ledger projection before commit.
        return tuple(fills)

    @staticmethod
    def _persist_dynamic_daily_limit(connection: Connection, snapshot: MarketSnapshot) -> None:
        context = snapshot.dynamic_price_limit_context
        if context is None:
            return
        fact = context.fact
        rule = context.derived_rule()
        if rule != snapshot.rule_resolution.rule:
            raise ValueError("snapshot rule differs from same-day limit fact")
        prior = connection.execute(
            text("""SELECT fact_sha256 FROM fao.grok_daily_price_limit
            WHERE instrument=:instrument AND trading_date=:date FOR UPDATE"""),
            {"instrument": fact.instrument, "date": fact.trading_date.value},
        ).scalar_one_or_none()
        conflicted = connection.execute(
            text("""SELECT EXISTS(SELECT 1 FROM fao.grok_daily_price_limit_conflict
            WHERE instrument=:instrument AND trading_date=:date)"""),
            {"instrument": fact.instrument, "date": fact.trading_date.value},
        ).scalar_one()
        if conflicted:
            raise DailyPriceLimitConflict(snapshot, prior or "0" * 64)
        if prior is not None:
            if prior != fact.content_sha256:
                raise DailyPriceLimitConflict(snapshot, prior)
            return
        lineage = context.quote_lineage
        if lineage is None or lineage.raw_manifest.content_hash != f"sha256:{fact.source_quote_sha256}":
            raise ValueError("new daily limit fact source quote is absent from certified Q4 window")
        connection.execute(
            text("""INSERT INTO fao.grok_daily_price_limit
            (instrument,trading_date,fact_sha256,policy_sha256,economic_sha256,source_quote_sha256,
             source_ref,source_time,acquired_at,lower_limit,upper_limit,derived_rule_id,derived_rule_sha256,
             first_snapshot_id)
            VALUES (:instrument,:date,:fact,:policy,:economic,:source_quote,:source_ref,:source_time,
                    :acquired,:lower,:upper,:rule_id,:rule_sha,:snapshot)"""),
            {
                "instrument": fact.instrument,
                "date": fact.trading_date.value,
                "fact": fact.content_sha256,
                "policy": fact.policy_sha256,
                "economic": fact.economic_sha256,
                "source_quote": fact.source_quote_sha256,
                "source_ref": fact.source_ref,
                "source_time": fact.source_time.value,
                "acquired": fact.acquired_at.value,
                "lower": fact.lower,
                "upper": fact.upper,
                "rule_id": rule.rule_id.value,
                "rule_sha": contract_rule_content_sha256(rule),
                "snapshot": snapshot.snapshot_id.value,
            },
        )

    @staticmethod
    def record_daily_limit_conflict(connection: Connection, error: DailyPriceLimitConflict, now: RecordedAt) -> None:
        fact = error.snapshot.dynamic_price_limit_context
        assert fact is not None
        connection.execute(
            text("""INSERT INTO fao.grok_daily_price_limit_conflict
            (instrument,trading_date,accepted_fact_sha256,rejected_fact_sha256,rejected_snapshot_id,detected_at)
            VALUES (:instrument,:date,:accepted,:rejected,:snapshot,:now)
            ON CONFLICT (instrument,trading_date,rejected_fact_sha256) DO NOTHING"""),
            {
                "instrument": fact.fact.instrument,
                "date": fact.fact.trading_date.value,
                "accepted": error.accepted_fact_sha256,
                "rejected": fact.fact.content_sha256,
                "snapshot": error.snapshot.snapshot_id.value,
                "now": now.value,
            },
        )
        PersistentSimulation.cancel_pending_open_for_limit_conflict(connection, fact.fact.instrument)

    @staticmethod
    def cancel_pending_open_for_limit_conflict(connection: Connection, instrument: str) -> None:
        connection.execute(
            text("""UPDATE fao.grok_simulation_order SET status='CANCELLED'
            WHERE instrument=:instrument AND source_ref='local-simulation:grok-002'
            AND status IN ('WORKING','PARTIALLY_FILLED')"""),
            {"instrument": instrument},
        )

    def _record_fill(
        self,
        connection: Connection,
        fill: Fill,
        snapshot: MarketSnapshot,
        order: Mapping[str, Any],
        model: str,
        pnl: Decimal,
    ) -> None:
        account_id = order["account_id"]
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_fill
            (fill_id,order_id,snapshot_id,instrument,direction,quantity,price,fee,filled_at,
             rule_id,rule_version,fill_model,source_ref)
            VALUES (:id,:order,:snapshot,:instrument,:direction,:quantity,:price,:fee,:now,
                    :rule,:version,:model,:source)"""),
            {
                "id": fill.fill_id.value,
                "order": fill.order_id.value,
                "snapshot": snapshot.snapshot_id.value,
                "instrument": fill.instrument,
                "direction": fill.direction.value,
                "quantity": fill.quantity,
                "price": fill.price,
                "fee": fill.fee,
                "now": fill.filled_at.value,
                "rule": order["rule_id"],
                "version": order["rule_version"],
                "model": model,
                "source": fill.source_ref,
            },
        )
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_ledger
            (entry_id,account_id,fill_id,entry_type,amount,recorded_at)
            VALUES (:id,:account,:fill,'FEE',:amount,:now)"""),
            {
                "id": EntityId.deterministic("ledger_entry", f"fee:{fill.fill_id}").value,
                "account": account_id,
                "fill": fill.fill_id.value,
                "amount": -fill.fee,
                "now": fill.filled_at.value,
            },
        )
        if pnl:
            connection.execute(
                text("""INSERT INTO fao.grok_simulation_ledger
                (entry_id,account_id,fill_id,entry_type,amount,recorded_at)
                VALUES (:id,:account,:fill,'REALIZED_PNL',:amount,:now)"""),
                {
                    "id": EntityId.deterministic("ledger_entry", f"pnl:{fill.fill_id}").value,
                    "account": account_id,
                    "fill": fill.fill_id.value,
                    "amount": pnl,
                    "now": fill.filled_at.value,
                },
            )
        connection.execute(
            text("""UPDATE fao.grok_simulation_account SET
            cash=cash+:pnl-:fee,realized_pnl=realized_pnl+:pnl,fees=fees+:fee,
            updated_at=:now WHERE account_id=:account"""),
            {"pnl": pnl, "fee": fill.fee, "now": fill.filled_at.value, "account": account_id},
        )

    @staticmethod
    def _account(connection: Connection) -> dict[str, Any]:
        row = (
            connection.execute(text("SELECT * FROM fao.grok_simulation_account WHERE singleton FOR UPDATE"))
            .mappings()
            .first()
        )
        if row is None:
            raise ValueError("simulation account has not been explicitly initialized")
        return cast(dict[str, Any], dict(row))

    @staticmethod
    def _record_market_mark(connection: Connection, snapshot: MarketSnapshot) -> None:
        quote = snapshot.active_observations[-1]
        if quote.bid_price is None or quote.ask_price is None:
            raise ValueError("consumed execution quote has no two-sided mark")
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_market_mark
            (snapshot_id,instrument,trading_date,as_of,bid_price,ask_price)
            VALUES (:id,:instrument,:date,:as_of,:bid,:ask)"""),
            {
                "id": snapshot.snapshot_id.value,
                "instrument": quote.reference.reference_id,
                "date": snapshot.trading_date_resolution.trading_date.value,
                "as_of": snapshot.as_of.value,
                "bid": quote.bid_price.amount,
                "ask": quote.ask_price.amount,
            },
        )

    @staticmethod
    def _equity(
        connection: Connection, account: Mapping[str, Any], snapshot: MarketSnapshot, now: RecordedAt
    ) -> dict[str, Any] | None:
        """Value every lot at a same-day, recently consumed exit-side quote."""
        quote = snapshot.active_observations[-1]
        if quote.bid_price is None or quote.ask_price is None:
            return None
        snapshot_date = snapshot.trading_date_resolution.trading_date.value
        current_instrument = quote.reference.reference_id
        lots = (
            connection.execute(
                text("""SELECT lot_id,instrument,direction,quantity,average_price,multiplier
                FROM fao.grok_simulation_lot WHERE account_id=:account ORDER BY lot_id"""),
                {"account": account["account_id"]},
            )
            .mappings()
            .all()
        )
        if lots:
            consumed = connection.execute(
                text("""SELECT snapshot_sha256 FROM fao.grok_simulation_market_event
                WHERE snapshot_id=:id AND status='CONSUMED'"""),
                {"id": snapshot.snapshot_id.value},
            ).scalar_one_or_none()
            if consumed != snapshot.expected_content_sha256:
                return None
            latest_current = connection.execute(
                text("""SELECT snapshot_id FROM fao.grok_simulation_market_mark
                WHERE instrument=:instrument ORDER BY consume_seq DESC LIMIT 1"""),
                {"instrument": current_instrument},
            ).scalar_one_or_none()
            if latest_current != snapshot.snapshot_id.value:
                return None
        marks: dict[str, Mapping[str, Any]] = {}
        for instrument in {lot["instrument"] for lot in lots}:
            latest = (
                connection.execute(
                    text("""SELECT m.snapshot_id,m.trading_date,m.as_of,m.bid_price,m.ask_price
                    FROM fao.grok_simulation_market_mark m
                    JOIN fao.grok_simulation_market_event e ON e.snapshot_id=m.snapshot_id
                    WHERE m.instrument=:instrument AND e.status='CONSUMED'
                    ORDER BY m.consume_seq DESC LIMIT 1"""),
                    {"instrument": instrument},
                )
                .mappings()
                .first()
            )
            if instrument == current_instrument:
                mark: Mapping[str, Any] = {
                    "snapshot_id": snapshot.snapshot_id.value,
                    "trading_date": snapshot_date,
                    "as_of": snapshot.as_of.value,
                    "bid_price": quote.bid_price.amount,
                    "ask_price": quote.ask_price.amount,
                }
            else:
                if latest is None:
                    return None
                mark = dict(latest)
            age = now.value - mark["as_of"]
            if mark["trading_date"] != snapshot_date or age < timedelta(0) or age > timedelta(seconds=30):
                return None
            marks[instrument] = mark
        basis: list[dict[str, str]] = []
        unrealized = Decimal(0)
        for lot in lots:
            mark = marks[lot["instrument"]]
            exit_price = mark["bid_price"] if lot["direction"] == "LONG" else mark["ask_price"]
            direction = Decimal(1) if lot["direction"] == "LONG" else Decimal(-1)
            lot_pnl = direction * (exit_price - lot["average_price"]) * lot["quantity"] * lot["multiplier"]
            unrealized += lot_pnl
            basis.append(
                {
                    "lot_id": str(lot["lot_id"]),
                    "mark_snapshot_id": str(mark["snapshot_id"]),
                    "quantity": str(lot["quantity"]),
                    "average_price": str(lot["average_price"]),
                    "exit_price": str(exit_price),
                    "multiplier": str(lot["multiplier"]),
                    "unrealized_pnl": str(lot_pnl),
                }
            )
        cash = account["cash"]
        return {"cash": cash, "unrealized_pnl": unrealized, "equity": cash + unrealized, "basis": basis}

    def _record_equity_mark(
        self, connection: Connection, account: Mapping[str, Any], snapshot: MarketSnapshot, now: RecordedAt
    ) -> None:
        current = self._account(connection)
        valuation = self._equity(connection, current, snapshot, now)
        if valuation is None:
            return  # A partial mark must never interrupt position protection or Q4 consumption.
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_equity_mark
            (snapshot_id,account_id,trading_date,as_of,valued_at,cash,unrealized_pnl,equity,valuation_basis)
            VALUES (:snapshot,:account,:date,:as_of,:valued_at,:cash,:unrealized,:equity,CAST(:basis AS jsonb))"""),
            {
                "snapshot": snapshot.snapshot_id.value,
                "account": account["account_id"],
                "date": snapshot.trading_date_resolution.trading_date.value,
                "as_of": snapshot.as_of.value,
                "valued_at": now.value,
                "cash": valuation["cash"],
                "unrealized": valuation["unrealized_pnl"],
                "equity": valuation["equity"],
                "basis": _json({"lots": valuation["basis"]}),
            },
        )

    @staticmethod
    def _roll_day(connection: Connection, row: dict[str, Any], snapshot: MarketSnapshot) -> None:
        trading_date = snapshot.trading_date_resolution.trading_date.value
        if row["daily_trading_date"] is not None and trading_date < row["daily_trading_date"]:
            raise ValueError("out-of-order trading date cannot reset daily loss baseline")
        if row["daily_trading_date"] != trading_date:
            held = connection.execute(
                text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_lot WHERE account_id=:account)"),
                {"account": row["account_id"]},
            ).scalar_one()
            baseline: Decimal | None = row["cash"] if not held else None
            previous_date = row["daily_trading_date"]
            if held and previous_date is not None and _consecutive_trading_dates(previous_date, trading_date, snapshot):
                previous = (
                    connection.execute(
                        text("""SELECT v.cash,v.equity,v.valuation_basis,m.consume_seq
                        FROM fao.grok_simulation_equity_mark v
                        JOIN fao.grok_simulation_market_mark m USING (snapshot_id)
                        WHERE v.account_id=:account AND v.trading_date=:date
                        ORDER BY m.consume_seq DESC LIMIT 1"""),
                        {"account": row["account_id"], "date": previous_date},
                    )
                    .mappings()
                    .first()
                )
                if previous is not None:
                    prior_lots = {
                        item["lot_id"]: (item["quantity"], item["average_price"], item["multiplier"])
                        for item in previous["valuation_basis"]["lots"]
                    }
                    current_lots = {
                        str(item["lot_id"]): (
                            str(item["quantity"]),
                            str(item["average_price"]),
                            str(item["multiplier"]),
                        )
                        for item in connection.execute(
                            text("""SELECT lot_id,quantity,average_price,multiplier
                            FROM fao.grok_simulation_lot WHERE account_id=:account"""),
                            {"account": row["account_id"]},
                        ).mappings()
                    }
                    included_marks = {item["mark_snapshot_id"] for item in previous["valuation_basis"]["lots"]}
                    later_marks = connection.execute(
                        text("""SELECT m.snapshot_id FROM fao.grok_simulation_market_mark m
                        WHERE m.trading_date=:date AND m.consume_seq>:previous_seq
                        AND EXISTS (SELECT 1 FROM fao.grok_simulation_lot l
                            WHERE l.account_id=:account AND l.instrument=m.instrument)"""),
                        {
                            "date": previous_date,
                            "previous_seq": previous["consume_seq"],
                            "account": row["account_id"],
                        },
                    ).scalars()
                    if (
                        row["cash"] == previous["cash"]
                        and current_lots == prior_lots
                        and all(str(mark_id) in included_marks for mark_id in later_marks)
                    ):
                        baseline = previous["equity"]
            connection.execute(
                text("""UPDATE fao.grok_simulation_account
                SET daily_trading_date=:date,daily_start_equity=:equity WHERE singleton"""),
                {"date": trading_date, "equity": baseline},
            )
            row["daily_trading_date"] = trading_date
            row["daily_start_equity"] = baseline

    @staticmethod
    def _eligible(snapshot: MarketSnapshot, now: RecordedAt) -> None:
        if not isinstance(snapshot, MarketSnapshot) or not isinstance(now, RecordedAt):
            raise TypeError("simulation requires a typed snapshot and timestamp")
        if snapshot.intended_purpose is not SnapshotPurpose.EXECUTION or snapshot.eligible_for(
            SnapshotPurpose.EXECUTION
        ):
            raise ValueError("simulation requires eligible Q4 execution snapshot")
        if now.value < snapshot.as_of.value or now.value - snapshot.as_of.value > timedelta(seconds=30):
            raise ValueError("simulation snapshot is stale")


def _consecutive_trading_dates(previous: date, current: date, snapshot: MarketSnapshot) -> bool:
    """Only a proven non-trading gap may reuse the last prior equity mark."""
    exchange = snapshot.rule_resolution.rule.instrument.variety.exchange
    day = previous + timedelta(days=1)
    while day < current:
        if any(
            schedule.exchange == exchange
            and schedule.trading_date.value == day
            and schedule.provenance.is_visible_at(snapshot.as_of)
            for schedule in snapshot.trading_calendar.schedules
        ):
            return False
        if day.weekday() < 5 and not any(
            closure.exchange == exchange
            and closure.calendar_date == day
            and closure.provenance.is_visible_at(snapshot.as_of)
            for closure in snapshot.trading_calendar.closures
        ):
            return False
        day += timedelta(days=1)
    return True


def _require_next_session_protection(snapshot: MarketSnapshot) -> None:
    """Refuse an OPEN that loses its reviewed protection rule next session."""

    current = snapshot.trading_date_resolution.trading_date.value
    rule = snapshot.rule_resolution.rule
    if not rule.offset_rules.close_allowed or not rule.offset_rules.close_today_allowed:
        raise ValueError("contract protection requires current-session close authority")
    date_service = TradingDateService(snapshot.trading_calendar)
    future = sorted(
        {
            schedule.trading_date.value
            for schedule in snapshot.trading_calendar.schedules
            if schedule.variety == rule.instrument.variety
            and schedule.trading_date.value > current
            and schedule.provenance.is_visible_at(snapshot.as_of)
            and any(
                resolved.schedule == schedule and resolved.trading_date == schedule.trading_date
                for session in schedule.sessions
                for phase in session.phases
                if phase.phase is SessionPhase.CONTINUOUS
                for resolved in (date_service.resolve(rule.instrument.variety, phase.starts_at, snapshot.as_of),)
                if not isinstance(resolved, Failure)
            )
        }
    )
    if not future:
        raise ValueError("contract protection lacks a visible next trading session")
    next_date = future[0]
    gap = current + timedelta(days=1)
    while gap < next_date:
        if gap.weekday() < 5 and not any(
            closure.exchange == rule.instrument.variety.exchange
            and closure.calendar_date == gap
            and closure.provenance.is_visible_at(snapshot.as_of)
            for closure in snapshot.trading_calendar.closures
        ):
            raise ValueError("contract protection has an unproven calendar gap")
        gap += timedelta(days=1)
    if next_date > rule.last_trading_date.value:
        raise ValueError("contract protection ends before the next trading session")
    context = snapshot.dynamic_price_limit_context
    if context is not None:
        next_session = TradingDate(next_date)
        try:
            next_economic = context.reviewed_rule_for(next_session, snapshot.as_of)
        except ValueError as error:
            raise ValueError("dynamic protection lacks approved next-session economics") from error
        try:
            context.reviewed_policy_for(next_session, snapshot.as_of)
        except ValueError as error:
            raise ValueError("dynamic protection lacks next-session close and limit-source coverage") from error
        if (
            not context.economic_rule.offset_rules.close_allowed
            or not context.economic_rule.offset_rules.close_today_allowed
            or not next_economic.offset_rules.close_allowed
            or not next_economic.offset_rules.close_today_allowed
            or next_economic.multiplier != rule.multiplier
            or next_date > next_economic.last_trading_date.value
        ):
            raise ValueError("dynamic protection lacks next-session close and limit-source coverage")
        return
    if rule.effective.effective_until is None or rule.effective.effective_until.value > next_date:
        return
    outcome = ContractRuleResolver(snapshot.contract_rule_registry).resolve(
        rule.instrument, TradingDate(next_date), snapshot.as_of
    )
    if isinstance(outcome, Failure):
        raise ValueError("contract protection lacks approved next-session exact rule")
    next_rule = outcome.rule
    if (
        not next_rule.offset_rules.close_allowed
        or next_rule.multiplier != rule.multiplier
        or next_date > next_rule.last_trading_date.value
    ):
        raise ValueError("contract protection lacks approved next-session close authority")


def _cancel_expired_orders(connection: Connection, account_id: object, now: RecordedAt) -> None:
    connection.execute(
        text("""UPDATE fao.grok_simulation_order SET status='CANCELLED'
        WHERE account_id=:account AND source_ref='local-simulation:grok-002'
        AND status IN ('WORKING','PARTIALLY_FILLED') AND expires_at<=:now"""),
        {"account": account_id, "now": now.value},
    )


def _fee_parts(fee: ContractFee) -> tuple[str, Decimal]:
    if fee.basis is FeeBasis.PER_LOT:
        assert fee.per_lot is not None
        return fee.basis.value, Decimal(str(fee.per_lot.amount))
    assert fee.notional_rate is not None
    return fee.basis.value, Decimal(str(fee.notional_rate.value))


def _fee(basis: str, value: Decimal, quantity: Decimal, price: Decimal, multiplier: Decimal) -> Decimal:
    if basis == FeeBasis.PER_LOT.value:
        return value * quantity
    if basis == FeeBasis.NOTIONAL_RATE.value:
        return price * quantity * multiplier * value
    raise ValueError("unknown contract fee basis")


def _order(row: Mapping[str, Any]) -> Order:
    return Order(
        EntityId("order", row["order_id"]),
        EntityId("execution_plan", row["execution_plan_id"])
        if row.get("execution_plan_id") is not None
        else EntityId.deterministic("execution_plan", f"grok:{row['plan_sha256']}"),
        str(row["instrument"]),
        TradeDirection(str(row["direction"])),
        Decimal(row["quantity"]),
        OrderStatus(str(row["status"])),
        Decimal(row["filled_quantity"]),
        created_at=RecordedAt.from_datetime(row["accepted_at"]),
        source_ref=str(row["source_ref"]),
    )


def _quote(snapshot: MarketSnapshot, direction: TradeDirection) -> tuple[Decimal, Decimal]:
    quote = snapshot.active_observations[-1]
    price = quote.ask_price if direction is TradeDirection.LONG else quote.bid_price
    size = quote.ask_size if direction is TradeDirection.LONG else quote.bid_size
    assert price is not None and size is not None
    return Decimal(str(price.amount)), Decimal(str(size.amount))


def _screened_entry_cancellation(
    snapshot: MarketSnapshot, direction: TradeDirection, stop: Decimal, target: Decimal | None, available: Decimal
) -> str | None:
    """Only a veto. A later good quote cannot revive a failed one-lot setup."""
    bid, bid_size = _quote(snapshot, TradeDirection.SHORT)
    ask, ask_size = _quote(snapshot, TradeDirection.LONG)
    if min(bid_size, ask_size, available) < 1:
        return "QUOTE_REVIEW_LIQUIDITY"
    long = direction is TradeDirection.LONG
    stop_hit = bid <= stop if long else ask >= stop
    if stop_hit:
        return "QUOTE_REVIEW_STOP"
    if target is None or (bid >= target if long else ask <= target):
        return "QUOTE_REVIEW_TARGET"
    tick = Decimal(str(snapshot.rule_resolution.rule.tick_size.amount))
    if not tick <= ask - bid <= 2 * tick:
        return "QUOTE_REVIEW_SPREAD"
    return None


def _bar(price: Decimal, size: Decimal, snapshot: MarketSnapshot) -> L1Bar:
    limits = snapshot.rule_resolution.rule.price_limits
    return L1Bar(
        price,
        price,
        price,
        price,
        size,
        Decimal(str(limits.upper_limit.amount)),
        Decimal(str(limits.lower_limit.amount)),
    )


def _json(payload: Mapping[str, Any]) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


__all__ = ["ContinuousSimulationConfig", "ContinuousSimulationState", "PersistentSimulation"]
