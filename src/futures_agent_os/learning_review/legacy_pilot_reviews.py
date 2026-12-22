"""Recover experimental pilot closes without inventing Main trade provenance."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import json
from uuid import UUID
from typing import Any

from sqlalchemy import Connection, text

from futures_agent_os.decision.trade_contracts import _canonical_value
from futures_agent_os.learning_review import PostTradeReviewer, ReviewQuality
from futures_agent_os.shared_kernel import EntityId
from futures_agent_os.reference_market_data import Instrument

from .arch_learning import digest, normalized
from .live_trade_reviews import read_live_trade_reviews


class LegacyPilotReviewPublisher:
    """Append owner-fact reviews only; no orders, learning work or activation."""

    def __init__(self, *, account_id: str, instruments: tuple[str, ...], decision_scope: str):
        self.account_id = UUID(account_id.removeprefix("simulation_account_"))
        expected = EntityId.deterministic("simulation_account", "maint003-live-pilot-v1")
        self.instruments = tuple(Instrument.from_reference_id(item.upper()).reference_id for item in instruments)
        self.decision_scope = decision_scope
        if (
            self.account_id != expected.value
            or not self.instruments
            or len(set(self.instruments)) != len(self.instruments)
            or not decision_scope.strip()
        ):
            raise ValueError("legacy recovery requires exact pilot account and configured contracts")

    def publish(self, connection: Connection, *, as_of: datetime, limit: int = 16) -> dict[str, object]:
        if as_of.tzinfo is None or as_of.utcoffset() is None or type(limit) is not int or not 1 <= limit <= 128:
            raise ValueError("legacy review publication requires aware cutoff and bounded count")
        # Only publishers share this transaction lock; execution owners are never
        # blocked on review/model work. Committed business facts remain untouched.
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": f"legacy-review:{self.account_id}"}
        )
        if connection.execute(text("SELECT to_regclass('fao.maint003_event_evidence')")).scalar_one() is None:
            return {"published": [], "deferred": []}
        existing = {
            item["source_episode_key"]
            for contract in self.instruments
            for item in read_live_trade_reviews(
                connection,
                account_id=str(self.account_id),
                instrument=contract,
                decision_scope=self.decision_scope,
                as_of=as_of,
                limit=20,
            )
        }
        plans = (
            connection.execute(
                text("""SELECT DISTINCT o.plan_id FROM fao.grok_simulation_order o
            JOIN fao.grok_simulation_fill f USING(order_id)
            WHERE o.account_id=:account AND o.instrument=ANY(:contracts)
            AND o.source_ref='local-simulation:protection' AND f.filled_at<=:cutoff
            ORDER BY o.plan_id"""),
                {"account": self.account_id, "contracts": list(self.instruments), "cutoff": as_of},
            )
            .scalars()
            .all()
        )
        published: list[str] = []
        deferred: list[dict[str, str]] = []
        for plan in plans:
            episode = f"maint003:{plan}"
            event_id = f"derived-review:{episode}:legacy-recovery-v1"
            if (
                episode in existing
                or connection.execute(
                    text("SELECT EXISTS(SELECT 1 FROM fao.maint003_event_evidence WHERE event_id=:id)"),
                    {"id": event_id},
                ).scalar_one()
            ):
                continue
            if len(published) + len(deferred) >= limit:
                break
            try:
                source = self._source(connection, plan, as_of)
            except ValueError as error:
                deferred.append({"episode": episode, "reason": str(error)})
                continue
            pnl = sum((row["amount"] for row in source["ledger"] if row["entry_type"] == "REALIZED_PNL"), Decimal(0))
            fees = -sum((row["amount"] for row in source["ledger"] if row["entry_type"] == "FEE"), Decimal(0))
            review = PostTradeReviewer().review_episode(
                episode_id=episode,
                closed=True,
                process_quality=ReviewQuality.UNKNOWN,
                outcome_quality=ReviewQuality.UNKNOWN,
                execution_quality=ReviewQuality.UNKNOWN,
                source_event_refs=tuple(f"decision:{row['request_key']}" for row in source["decisions"])
                + tuple(f"execution:{row['fill_id']}" for row in source["executions"])
                + tuple(f"accounting:{row['entry_id']}" for row in source["ledger"])
                + tuple(source["retained_event_refs"]),
                findings=(
                    "本轮来自接管前未验证收益表现的盘口量差模拟试验，不是Main新交易。",
                    f"本轮已平仓，账本记录已实现盈亏{pnl}元，费用{fees}元。",
                    "依据已提交的订单、成交、账本及重点事件留存补发复盘；连续市场路径与策略收益尚未验证。",
                ),
            )
            recorded = max(as_of, connection.execute(text("SELECT clock_timestamp()")).scalar_one())
            payload = normalized(
                {
                    "mode": "LIVE_SOURCE_POST_TRADE_REVIEW",
                    "event_id": event_id,
                    "actual_contract": source["executions"][0]["instrument"],
                    "event_at": recorded,
                    "review_recorded_at": recorded,
                    "source_decision_scope": "maint003-live-pilot",
                    "experimental_strategy": True,
                    "real_order_routing": False,
                    "explanation": "旧试点持仓实际平仓后补发复盘，保留原始交易来源与实际发布时间。",
                    "derivation": "legacy-pilot-owner-facts-v1",
                    "source": source,
                    "source_sha256": digest(source),
                    "closed_reviews": [_canonical_value(review)],
                }
            )
            connection.execute(
                text("""INSERT INTO fao.maint003_event_evidence(event_id,actual_contract,event_at,payload)
                VALUES(:id,:contract,:at,CAST(:payload AS jsonb)) ON CONFLICT DO NOTHING"""),
                {
                    "id": event_id,
                    "contract": payload["actual_contract"],
                    "at": recorded,
                    "payload": json.dumps(payload),
                },
            )
            published.append(episode)
        return {"published": published, "deferred": deferred}

    def _source(self, connection: Connection, plan: UUID, cutoff: datetime) -> dict[str, Any]:
        orders = [
            dict(row)
            for row in connection.execute(
                text("SELECT * FROM fao.grok_simulation_order WHERE plan_id=:plan"), {"plan": plan}
            ).mappings()
        ]
        entries = [row for row in orders if row["source_ref"] != "local-simulation:protection"]
        if (
            not entries
            or any(
                row["account_id"] != self.account_id
                or row["instrument"] not in self.instruments
                or row["accepted_at"] > cutoff
                or row["status"] in {"WORKING", "PARTIALLY_FILLED"}
                for row in orders
            )
            or any(
                row["producer_claim"] is not None
                or not row["request_key"].startswith("maint003:")
                or row["source_ref"] != "local-simulation:grok-002"
                for row in entries
            )
        ):
            raise ValueError("LEGACY_PROVENANCE_OR_SCOPE_UNAVAILABLE")
        decisions = [
            dict(row)
            for row in connection.execute(
                text("SELECT * FROM fao.grok_simulation_decision WHERE order_id=ANY(:ids)"),
                {"ids": [row["order_id"] for row in entries]},
            ).mappings()
        ]
        if len(decisions) != len(entries) or any(
            row["decision"] != "TRADE" or row["accepted_at"] > cutoff for row in decisions
        ):
            raise ValueError("LEGACY_DECISION_UNAVAILABLE")
        executions = [
            dict(row)
            for row in connection.execute(
                text("""SELECT f.*,o.multiplier FROM fao.grok_simulation_fill f
            JOIN fao.grok_simulation_order o USING(order_id) WHERE o.plan_id=:plan ORDER BY f.filled_at,f.fill_id"""),
                {"plan": plan},
            ).mappings()
        ]
        opening = [row for row in executions if row["source_ref"] == "local-simulation:quote"]
        exits = [row for row in executions if row["source_ref"] == "local-simulation:protection"]
        if not opening or not exits or len(opening) + len(exits) != len(executions):
            raise ValueError("LEGACY_CLOSED_FILLS_UNAVAILABLE")
        direction = opening[0]["direction"]
        contract = opening[0]["instrument"]
        if (
            any(row["instrument"] != contract or row["filled_at"] > cutoff for row in executions)
            or any(row["direction"] != direction for row in opening)
            or any(row["direction"] == direction for row in exits)
            or sum(row["quantity"] for row in opening) != sum(row["quantity"] for row in exits)
        ):
            raise ValueError("LEGACY_PARTIAL_OR_DIFFERENT_EXECUTIONS")
        lots = [EntityId.deterministic("position_lot", "fill_" + str(row["fill_id"])).value for row in opening]
        if connection.execute(
            text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_lot WHERE lot_id=ANY(:lots))"), {"lots": lots}
        ).scalar_one():
            raise ValueError("LEGACY_POSITION_STILL_OPEN")
        ledger = [
            dict(row)
            for row in connection.execute(
                text("""SELECT l.* FROM fao.grok_simulation_ledger l
            JOIN fao.grok_simulation_fill f USING(fill_id) JOIN fao.grok_simulation_order o USING(order_id)
            WHERE o.plan_id=:plan ORDER BY l.recorded_at,l.entry_id"""),
                {"plan": plan},
            ).mappings()
        ]
        if (
            not ledger
            or any(row["account_id"] != self.account_id or row["recorded_at"] > cutoff for row in ledger)
            or any(
                sum(
                    (
                        item["amount"]
                        for item in ledger
                        if item["fill_id"] == fill["fill_id"] and item["entry_type"] == "FEE"
                    ),
                    Decimal(0),
                )
                != -fill["fee"]
                or sum(item["fill_id"] == fill["fill_id"] and item["entry_type"] == "FEE" for item in ledger) != 1
                for fill in executions
            )
        ):
            raise ValueError("LEGACY_LEDGER_UNAVAILABLE_OR_DIFFERENT")
        expected_pnl = sum(
            (row["price"] * row["quantity"] * row["multiplier"] * (1 if row in exits else -1) for row in executions),
            Decimal(0),
        ) * (1 if direction == "LONG" else -1)
        if sum((row["amount"] for row in ledger if row["entry_type"] == "REALIZED_PNL"), Decimal(0)) != expected_pnl:
            raise ValueError("LEGACY_PNL_LEDGER_DIFFERENT")
        remaining = Decimal(0)
        for row in executions:
            remaining += row["quantity"] * (1 if row in opening else -1)
            if remaining < 0:
                raise ValueError("LEGACY_EXECUTION_SEQUENCE_DIFFERENT")
        refs = []
        for fill in executions:
            matches = []
            for table, column, path in (
                ("maint003_event_evidence", "actual_contract", "payload->'fills'"),
                ("maint004_market_evidence", "instrument", "payload->'changes'->'fills'"),
            ):
                if (
                    connection.execute(text("SELECT to_regclass(:table)"), {"table": f"fao.{table}"}).scalar_one()
                    is None
                ):
                    continue
                matches += [
                    (table, dict(row))
                    for row in connection.execute(
                        text(f"""SELECT event_id,payload FROM fao.{table}
                    WHERE {column}=:contract AND event_at<=:cutoff AND {path} @> CAST(:fill AS jsonb)"""),
                        {
                            "contract": contract,
                            "cutoff": cutoff,
                            "fill": json.dumps([{"fill_id": "fill_" + str(fill["fill_id"])}]),
                        },
                    ).mappings()
                ]
            valid = []
            for table, event in matches:
                payload = event["payload"]
                retained = (
                    payload.get("fills", [])
                    if table == "maint003_event_evidence"
                    else payload.get("changes", {}).get("fills", [])
                )
                for item in retained:
                    if (
                        item.get("fill_id") == "fill_" + str(fill["fill_id"])
                        and all(
                            str(item.get(key)) == str(fill[key]) for key in ("instrument", "direction", "source_ref")
                        )
                        and all(Decimal(item[key]) == fill[key] for key in ("quantity", "price", "fee"))
                        and item.get("order_id") == "order_" + str(fill["order_id"])
                        and datetime.fromisoformat(item["filled_at"]) == fill["filled_at"]
                    ):
                        valid.append(f"{table}:{event['event_id']}")
            if not valid:
                raise ValueError("LEGACY_RETAINED_FILL_SOURCE_UNAVAILABLE")
            refs.extend(valid)
        return {
            "orders": orders,
            "decisions": decisions,
            "executions": executions,
            "ledger": ledger,
            "retained_event_refs": sorted(set(refs)),
        }
