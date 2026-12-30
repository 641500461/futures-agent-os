"""Publish canonical closed-trade reviews independently from execution and models."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from uuid import UUID

from sqlalchemy import Connection, text

from .arch_learning import LearningWorker, digest, episode_source


class CanonicalReviewPublisher:
    """Recover close -> typed review/reflection; research remains at FREEZE."""

    def __init__(self, *, account_id: str, instruments: tuple[str, ...], strategy_ref: str, decision_scope: str):
        self.account_id = UUID(account_id.removeprefix("simulation_account_"))
        self.instruments = tuple(instrument.upper() for instrument in instruments)
        self.strategy_ref = strategy_ref
        self.decision_scope = decision_scope
        if not self.instruments or not strategy_ref or not decision_scope:
            raise ValueError("canonical review publication requires exact owner scope")

    def publish(self, connection: Connection, *, as_of: datetime, limit: int = 16) -> dict[str, object]:
        if as_of.tzinfo is None or as_of.utcoffset() is None or type(limit) is not int or not 1 <= limit <= 128:
            raise ValueError("review publication requires aware cutoff and bounded count")
        keys = (
            connection.execute(
                text("""SELECT DISTINCT split_part(o.request_key,':',2) AS episode_key
            FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id)
            WHERE o.account_id=:account AND o.instrument=ANY(:instruments)
            AND o.source_ref='local-simulation:protection' AND f.filled_at<=:cutoff
            AND EXISTS(SELECT 1 FROM fao.arch_trade_intent i
                JOIN fao.grok_simulation_order e ON e.order_id=i.order_id
                WHERE e.plan_id=o.plan_id AND i.outcome='RESOLVED'
                AND i.requested->'plan'->>'strategy_ref'=:strategy
                AND e.producer_claim->>'decision_scope'=:scope)
            AND NOT EXISTS(SELECT 1 FROM fao.arch_learning_episode e
                WHERE e.episode_key=split_part(o.request_key,':',2))
            ORDER BY episode_key LIMIT :limit"""),
                {
                    "account": self.account_id,
                    "instruments": list(self.instruments),
                    "strategy": self.strategy_ref,
                    "scope": self.decision_scope,
                    "cutoff": as_of,
                    "limit": limit,
                },
            )
            .scalars()
            .all()
        )
        published, deferred = [], []
        for key in keys:
            connection.execute(
                text("""INSERT INTO agent_shadow.learning_work(episode_key,available_at,updated_at)
                VALUES(:key,:now,:now) ON CONFLICT DO NOTHING"""),
                {"key": key, "now": as_of},
            )
            work = (
                connection.execute(
                    text("SELECT * FROM agent_shadow.learning_work WHERE episode_key=:key FOR UPDATE"),
                    {"key": key},
                )
                .mappings()
                .one()
            )
            if (
                work["phase"] != "REVIEW"
                or work["available_at"] > as_of
                or (work["lease_until"] is not None and work["lease_until"] > as_of)
            ):
                continue
            try:
                source = episode_source(connection, key)
                if (
                    UUID(source["account_id"]) != self.account_id
                    or source["instrument"] not in self.instruments
                    or source["strategy_ref"] != self.strategy_ref
                    or datetime.fromisoformat(source["closed_at"]) > as_of
                ):
                    raise ValueError("CANONICAL_REVIEW_SCOPE_OR_CUTOFF_DIFFERENT")
                original_claim = connection.execute(
                    text("SELECT producer_claim FROM fao.grok_simulation_order WHERE order_id=:order"),
                    {"order": UUID(source["entry"]["order_id"])},
                ).scalar_one()
                if original_claim is None or original_claim.get("decision_scope") != self.decision_scope:
                    raise ValueError("CANONICAL_REVIEW_ORIGINAL_SCOPE_UNAVAILABLE_OR_DIFFERENT")
                source["decision_scope"] = original_claim["decision_scope"]
                value = LearningWorker._review(source)
            except ValueError as error:
                connection.execute(
                    text("""UPDATE agent_shadow.learning_work SET available_at=:retry,last_error=:error,
                    attempts=attempts+1,updated_at=:now WHERE episode_key=:key"""),
                    {"retry": as_of + timedelta(seconds=30), "error": str(error), "now": as_of, "key": key},
                )
                deferred.append(key)
                continue
            recorded = max(as_of, connection.execute(text("SELECT clock_timestamp()")).scalar_one())
            inserted = connection.execute(
                text("""INSERT INTO fao.arch_learning_episode
                (episode_key,account_id,instrument,source,source_sha256,review,reflection,reviewed_at)
                VALUES(:key,:account,:instrument,CAST(:source AS jsonb),:sha,
                CAST(:review AS jsonb),CAST(:reflection AS jsonb),:now)
                ON CONFLICT DO NOTHING RETURNING episode_key"""),
                {
                    "key": key,
                    "account": self.account_id,
                    "instrument": source["instrument"],
                    "source": json.dumps(source),
                    "sha": digest(source),
                    "review": json.dumps(value["review"]),
                    "reflection": json.dumps(value["reflection"]),
                    "now": recorded,
                },
            ).scalar_one_or_none()
            if inserted is None:
                continue
            connection.execute(
                text("""UPDATE agent_shadow.learning_work SET phase='FREEZE',generation=generation+1,
                lease_owner=NULL,lease_until=NULL,available_at=:now,updated_at=:now,last_error=NULL
                WHERE episode_key=:key"""),
                {"key": key, "now": recorded},
            )
            published.append(key)
        return {"published": published, "deferred": deferred, "research_status": "PENDING_REGISTERED_EXPERIMENT"}
