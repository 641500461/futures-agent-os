"""Configured live quote experiment over existing deterministic SQL owners.

Selected observations, decisions and returned business facts commit together.
The 20% imbalance baseline is an explicitly unvalidated simulation experiment.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
import json
from typing import Any

from sqlalchemy import Connection, text

from futures_agent_os.accounting_settlement.persistent_simulation import (
    ContinuousSimulationConfig,
    PersistentSimulation,
)
from futures_agent_os.adapters.tqsdk_strategy_agent import (
    TqQuoteStrategyAgent,
    TqQuoteStrategyPolicy,
    snapshot_artifact_ref,
)
from futures_agent_os.agent_orchestration import (
    AgentRoleId,
    AgentTaskEnvelope,
    ArtifactKind,
    CATALOG_VERSION,
    TriggerSource,
    definition_for,
)
from futures_agent_os.decision.trade_contracts import _canonical_value
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.learning_review import PostTradeReviewer, ReviewQuality
from futures_agent_os.reference_market_data import MarketSnapshot, StoredDataset
from futures_agent_os.reference_market_data.event_quote_retention import RollingQuoteBuffer
from futures_agent_os.shared_kernel import EntityId, RecordedAt, TraceContext


class LivePilotSimulation:
    """Caller owns one SQL transaction per input snapshot, including evidence."""

    def __init__(self, *, instruments: tuple[str, ...] = ()) -> None:
        from .tqsdk_quotes import _identity

        if len(instruments) != len({symbol.upper() for symbol in instruments}):
            raise ValueError("live simulation requires unique exact configured contracts")
        for symbol in instruments:
            if _identity(symbol)[2]:
                raise ValueError("live simulation requires exact configured contracts")
        self.instruments = frozenset(symbol.upper() for symbol in instruments)
        self.owner = PersistentSimulation()
        self.account_id = EntityId.deterministic("simulation_account", "maint003-live-pilot-v1")
        self.constitution = RiskConstitution(
            "maint003-experimental-imbalance",
            1,
            "9" * 64,
            Decimal("1000"),
            Decimal("1000000"),
            Decimal("100"),
            Decimal("0.20"),
        )
        self.strategy = TqQuoteStrategyAgent(
            TqQuoteStrategyPolicy(
                minimum_imbalance=Decimal("0.20"),
                target_exposure=Decimal("1"),
                max_loss=Decimal("1000"),
            )
        )

    def initialize(self, connection: Connection, now: RecordedAt) -> None:
        self.owner.initialize(connection, self.account_id, now, ContinuousSimulationConfig())
        connection.execute(
            text("""CREATE TABLE IF NOT EXISTS fao.maint003_event_evidence (
            event_id TEXT PRIMARY KEY, actual_contract TEXT NOT NULL,
            event_at TIMESTAMPTZ NOT NULL, payload JSONB NOT NULL)""")
        )

    def has_exposure(self, connection: Connection) -> bool:
        state = self.owner.state(connection)
        return bool(state.positions or state.pending_orders)

    def process(
        self,
        connection: Connection,
        snapshot: MarketSnapshot,
        buffer: RollingQuoteBuffer,
        *,
        assess: bool = True,
        selected_datasets: tuple[StoredDataset, ...] = (),
    ) -> dict[str, Any] | None:
        contract = snapshot.rule_resolution.rule.instrument.reference_id
        if contract not in self.instruments:
            raise ValueError("live simulation snapshot is outside configured exact contracts")
        # The account lock is the same arbitration used by the existing owner.
        state_before = self.owner.state(connection)
        exposure = bool(state_before.positions or state_before.pending_orders)
        if not assess and not exposure:
            return None
        key = f"maint003:{snapshot.snapshot_id}"
        prior = connection.execute(
            text("SELECT payload FROM fao.maint003_event_evidence WHERE event_id=:id"),
            {"id": key},
        ).scalar_one_or_none()
        if prior is not None:
            if prior["snapshot_sha256"] != snapshot.expected_content_sha256:
                raise ValueError("pilot snapshot identity reused with different source content")
            return dict(prior)
        now = snapshot.as_of
        fills = self.owner.consume_snapshot(connection, snapshot, now) if exposure else ()
        order = None
        proposal = None
        reason = None
        outcome = "MONITORING"
        # A position on any configured instrument blocks a new opening. Protection
        # still sees each accepted quote, independently from the minute strategy.
        state = self.owner.state(connection)
        if assess and not state.positions and not state.pending_orders and not fills:
            ref = snapshot_artifact_ref(snapshot)
            identity = str(snapshot.snapshot_id)
            correlation = EntityId.deterministic("correlation", identity)
            task = AgentTaskEnvelope(
                EntityId.deterministic("agent_task", identity),
                EntityId.deterministic("session", identity),
                correlation,
                TraceContext(correlation, EntityId.deterministic("trace", identity)),
                AgentRoleId.STRATEGY.value,
                CATALOG_VERSION,
                "assess certified quote for isolated experimental simulation",
                "propose direction or no trade, never an order",
                (TriggerSource.MARKET,),
                (ref,),
                (),
                ("market_snapshot",),
                definition_for(AgentRoleId.STRATEGY.value).budget,
                (ArtifactKind.STRATEGY_CANDIDATE,),
                now,
                RecordedAt.from_datetime(now.value + timedelta(seconds=30)),
            )
            proposal = self.strategy.propose(task, snapshot)
            if proposal.candidate is not None and proposal.candidate.decision.value == "NO_TRADE":
                previous = connection.execute(
                    text("""SELECT payload->>'outcome' FROM fao.maint003_event_evidence
                    WHERE actual_contract=:contract ORDER BY event_at DESC,event_id DESC LIMIT 1"""),
                    {"contract": contract},
                ).scalar_one_or_none()
                if previous == "NO_TRADE":
                    return None
            try:
                with connection.begin_nested():
                    # A selected opening quote establishes its durable daily
                    # price-limit and equity facts before owner admission. No
                    # order exists yet, so it cannot fill on this same quote.
                    if not exposure and proposal.candidate is not None and proposal.candidate.decision.value == "TRADE":
                        self.owner.consume_snapshot(connection, snapshot, now)
                    order = self.owner.accept_proposal(
                        connection,
                        request_key=key,
                        proposal=proposal,
                        snapshot=snapshot,
                        constitution=self.constitution,
                        now=now,
                    )
                outcome = "SIMULATED_ORDER_ACCEPTED" if order else "NO_TRADE"
            except ValueError as error:
                # Owner refusals are selected decisions with zero business effects.
                outcome, reason = "OWNER_REJECTED", str(error)
        if fills:
            outcome = "SIMULATED_FILL"
        if outcome == "MONITORING":
            return None
        if outcome == "OWNER_REJECTED":
            previous = (
                connection.execute(
                    text("""SELECT payload->>'outcome' AS outcome,payload->>'reason' AS reason
                FROM fao.maint003_event_evidence WHERE actual_contract=:contract
                ORDER BY event_at DESC,event_id DESC LIMIT 1"""),
                    {"contract": contract},
                )
                .mappings()
                .first()
            )
            if previous is not None and previous["outcome"] == outcome and previous["reason"] == reason:
                return None
        state_after = self.owner.state(connection)
        if fills:
            explanation = "根据随后真实收到的对手报价完成模拟成交，成交数量受可见挂单量限制。"
            if not state_after.positions:
                explanation += "本轮持仓已退出，可核对成交、费用和账户变化。"
        elif order:
            explanation = "买卖挂单量差异达到20%的试验条件，领域程序核对风险后接受模拟委托，等待后续报价撮合。"
        elif outcome == "NO_TRADE":
            explanation = "买卖挂单量差异没有达到20%的试验条件，没有提交模拟委托。"
        else:
            explanation = "盘口达到试验条件，但领域程序拒绝开仓。"
        payload = {
            "mode": "LIVE_SOURCE_EXPERIMENTAL_SIMULATION",
            "experimental_strategy": True,
            "strategy_ref": "tqsdk-q4-imbalance-v1",
            "minimum_imbalance": "0.20",
            "performance_validated": False,
            "outcome": outcome,
            "reason": reason,
            "explanation": explanation,
            "actual_contract": contract,
            "event_at": now.value.isoformat(),
            "snapshot_sha256": snapshot.expected_content_sha256,
            "snapshot": _canonical_value(snapshot),
            "daily_source_trading_date": (
                str(snapshot.dynamic_price_limit_context.fact.trading_date)
                if snapshot.dynamic_price_limit_context is not None
                else None
            ),
            "daily_source_quote": (
                json.loads(snapshot.dynamic_price_limit_context.quote_lineage.quote_json)
                if snapshot.dynamic_price_limit_context is not None
                and snapshot.dynamic_price_limit_context.quote_lineage is not None
                else None
            ),
            "source_datasets": [
                {"manifest": _canonical_value(dataset.manifest), "content": dataset.content.decode("utf-8")}
                for dataset in selected_datasets
            ],
            "proposal": _canonical_value(proposal),
            "order": _canonical_value(order),
            "fills": _canonical_value(fills),
            "account_after": _canonical_value(state_after),
            "quote_window": buffer.snapshot(contract, event_at=now.value, window_before=timedelta(seconds=3)),
            "real_order_routing": False,
            "closed_reviews": self._closed_reviews(connection, fills) if fills and not state_after.positions else [],
        }
        payload = json.loads(json.dumps(payload, ensure_ascii=False, default=str))
        connection.execute(
            text("""INSERT INTO fao.maint003_event_evidence(event_id,actual_contract,event_at,payload)
            VALUES (:id,:contract,:at,CAST(:payload AS jsonb))"""),
            {"id": key, "contract": contract, "at": now.value, "payload": json.dumps(payload, ensure_ascii=False)},
        )
        return payload

    @staticmethod
    def _closed_reviews(connection: Connection, fills) -> list[dict[str, Any]]:
        reviews = []
        for fill in fills:
            if fill.source_ref != "local-simulation:protection":
                continue
            plan = connection.execute(
                text("SELECT plan_id FROM fao.grok_simulation_order WHERE order_id=:id"),
                {"id": fill.order_id.value},
            ).scalar_one()
            executions = (
                connection.execute(
                    text("""SELECT f.fill_id,f.price,f.quantity,f.direction,f.source_ref
                FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id)
                WHERE o.plan_id=:plan ORDER BY f.filled_at,f.fill_id"""),
                    {"plan": plan},
                )
                .mappings()
                .all()
            )
            ledger = (
                connection.execute(
                    text("""SELECT l.entry_id,l.entry_type,l.amount
                FROM fao.grok_simulation_ledger l JOIN fao.grok_simulation_fill f USING(fill_id)
                JOIN fao.grok_simulation_order o USING(order_id)
                WHERE o.plan_id=:plan ORDER BY l.recorded_at,l.entry_id"""),
                    {"plan": plan},
                )
                .mappings()
                .all()
            )
            pnl = sum((row["amount"] for row in ledger if row["entry_type"] == "REALIZED_PNL"), Decimal(0))
            fees = -sum((row["amount"] for row in ledger if row["entry_type"] == "FEE"), Decimal(0))
            review = PostTradeReviewer().review_episode(
                episode_id=f"maint003:{plan}",
                closed=True,
                process_quality=ReviewQuality.UNKNOWN,
                outcome_quality=ReviewQuality.UNKNOWN,
                execution_quality=ReviewQuality.UNKNOWN,
                source_event_refs=(f"decision:{plan}",)
                + tuple(f"execution:{row['fill_id']}" for row in executions)
                + tuple(f"accounting:{row['entry_id']}" for row in ledger),
                findings=(
                    "本轮使用未验证收益表现的盘口量差试验策略。",
                    "所有模拟成交均使用委托接受后实际收到的报价，按可见对手挂单量限制数量。",
                    f"本轮已平仓，账本记录已实现盈亏{pnl}元，费用{fees}元。",
                    "连续市场路径只保留了重点事件附近的已观察报价，无法据此证明策略具有长期收益。",
                ),
            )
            reviews.append(_canonical_value(review))
        return reviews
