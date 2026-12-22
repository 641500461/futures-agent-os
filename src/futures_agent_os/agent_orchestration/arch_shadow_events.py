"""Bounded read-only source event adapters for ARCH-002 shadow research."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Engine, text

from futures_agent_os.agent_orchestration.arch_shadow import CalendarEvent, digest, utc
from futures_agent_os.agent_orchestration.v3_durable import TriggerOrigin


@dataclass(frozen=True)
class ShadowSourceEvent:
    origin: TriggerOrigin
    source_ref: str
    observed_at: datetime
    facts: dict[str, object]

    def __post_init__(self) -> None:
        if self.origin not in {TriggerOrigin.MARKET, TriggerOrigin.ACCOUNT, TriggerOrigin.SYSTEM}:
            raise ValueError("unsupported shadow source event")
        if not self.source_ref or utc(self.observed_at) != self.observed_at:
            raise ValueError("source event needs canonical ref and UTC time")

    def key(self, base: CalendarEvent) -> str:
        return f"{self.cooldown_key(base)}:{digest(self.source_ref)}"

    def cooldown_key(self, base: CalendarEvent) -> str:
        # One event of each kind per ten-minute bucket and exact decision scope.
        epoch = int(utc(self.observed_at).timestamp())
        bucket = epoch - epoch % 600
        return ":".join(
            (
                "arch002",
                self.origin.value.lower(),
                base.account_id,
                base.decision_scope,
                base.instrument,
                base.calendar_sha256,
                str(bucket),
            )
        )

    def payload(self, base: CalendarEvent) -> dict[str, object]:
        return {
            **base.payload(),
            "scheduled_for": utc(self.observed_at).isoformat(),
            "event_origin": self.origin.value,
            "source_event_ref": self.source_ref,
            "source_event_sha256": digest(self.facts),
            "source_event_at": utc(self.observed_at).isoformat(),
            "cooldown_key": self.cooldown_key(base),
            "event_facts": self.facts,
        }


class SourceEventReader:
    """Read source-owner event records; never modifies source business state."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def recent(
        self, *, instrument: str, account_id: str, now: datetime, system_symbol: str | None = None
    ) -> tuple[ShadowSourceEvent, ...]:
        instant = utc(now)
        with self.engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SET TRANSACTION READ ONLY"))
                market = (
                    connection.execute(
                        text("""SELECT snapshot_id,snapshot_sha256,source_ref,
                    event_time,available_time,processed_at
                    FROM fao.grok_simulation_market_event
                    WHERE instrument=:instrument AND status='CONSUMED'
                      AND processed_at>:market_start AND processed_at<=:now
                      AND event_time<=:now AND available_time<=:now
                    ORDER BY processed_at DESC,snapshot_id DESC LIMIT 1"""),
                        {
                            "instrument": instrument,
                            "market_start": instant - timedelta(seconds=30),
                            "now": instant,
                        },
                    )
                    .mappings()
                    .first()
                )
                account = (
                    connection.execute(
                        text("""SELECT c.paused,c.updated_at,c.request_id,a.account_id
                    FROM fao.grok_operator_control c JOIN fao.grok_simulation_account a USING (singleton)
                    WHERE a.account_id=CAST(:account AS uuid) AND c.updated_at>:start AND c.updated_at<=:now
                    ORDER BY c.updated_at DESC LIMIT 1"""),
                        {
                            "account": account_id,
                            "start": instant - timedelta(minutes=5),
                            "now": instant,
                        },
                    )
                    .mappings()
                    .first()
                )
                system = (
                    connection.execute(
                        text("""SELECT outage_id,started_at,ended_at,reason,symbol,
                    recovered_snapshot_id FROM fao.grok_simulation_outage
                    WHERE (symbol IS NULL OR symbol=:instrument OR symbol=:system_symbol)
                      AND ((started_at>:start AND started_at<=:now)
                        OR (ended_at>:start AND ended_at<=:now))
                      AND (ended_at IS NULL OR ended_at<=:now)
                    ORDER BY COALESCE(ended_at,started_at) DESC,outage_id DESC LIMIT 1"""),
                        {
                            "instrument": instrument,
                            "system_symbol": system_symbol,
                            "start": instant - timedelta(minutes=5),
                            "now": instant,
                        },
                    )
                    .mappings()
                    .first()
                )
        result: list[ShadowSourceEvent] = []
        if market is not None:
            facts: dict[str, object] = {
                "snapshot_id": f"market_snapshot_{market['snapshot_id']}",
                "snapshot_sha256": str(market["snapshot_sha256"]),
                "source_ref": str(market["source_ref"]),
                "event_time": utc(market["event_time"]).isoformat(),
                "available_time": utc(market["available_time"]).isoformat(),
                "processed_at": utc(market["processed_at"]).isoformat(),
            }
            result.append(
                ShadowSourceEvent(TriggerOrigin.MARKET, str(facts["snapshot_id"]), utc(market["processed_at"]), facts)
            )
        if account is not None:
            facts = {
                "account_id": str(account["account_id"]),
                "paused": bool(account["paused"]),
                "request_id": str(account["request_id"]),
                "updated_at": utc(account["updated_at"]).isoformat(),
            }
            result.append(
                ShadowSourceEvent(
                    TriggerOrigin.ACCOUNT,
                    f"operator-control:{account['request_id']}:{utc(account['updated_at']).isoformat()}",
                    utc(account["updated_at"]),
                    facts,
                )
            )
        if system is not None:
            event_at = system["ended_at"] if system["ended_at"] is not None else system["started_at"]
            facts = {
                "outage_id": int(system["outage_id"]),
                "reason": str(system["reason"]),
                "symbol": system["symbol"],
                "started_at": utc(system["started_at"]).isoformat(),
                "ended_at": None if system["ended_at"] is None else utc(system["ended_at"]).isoformat(),
                "recovered_snapshot_id": None
                if system["recovered_snapshot_id"] is None
                else str(system["recovered_snapshot_id"]),
            }
            result.append(
                ShadowSourceEvent(
                    TriggerOrigin.SYSTEM,
                    f"simulation-outage:{system['outage_id']}:{'ended' if system['ended_at'] else 'started'}",
                    utc(event_at),
                    facts,
                )
            )
        return tuple(result)
