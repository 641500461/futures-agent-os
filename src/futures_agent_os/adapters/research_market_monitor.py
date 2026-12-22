"""Local derived-only market observation; no model, orders, or business authority."""

from __future__ import annotations

from datetime import datetime, time
import json
from pathlib import Path
from threading import RLock
from typing import Any
from zoneinfo import ZoneInfo

from .ram_research_pilot import RamResearchPilot
from .tqsdk_quotes import TqQuoteFact, _identity


class DerivedMonitorJournal:
    """Bounded latest observations, deliberately excluding source quote evidence."""

    def __init__(self, path: Path, *, limit: int = 256) -> None:
        if type(limit) is not int or not 8 <= limit <= 1000:
            raise ValueError("MONITOR_RETENTION_LIMIT_INVALID")
        self.path, self.limit = path, limit
        self.events: list[dict[str, Any]] = []
        if path.exists():
            payload = json.loads(path.read_text())
            if payload.get("schema") != "arch008-derived-monitor-journal/1":
                raise ValueError("MONITOR_JOURNAL_SCHEMA_INVALID")
            self.events = payload["events"][-limit:]

    def list_events(self, *, limit: int = 100) -> tuple[dict[str, Any], ...]:
        return tuple(reversed(self.events[-limit:]))

    def freeze(self, **request: Any) -> dict[str, Any]:
        basis = request["reasoning_basis"]
        event = {
            "event_id": request["event_id"],
            "event_kind": "RESEARCH_DECISION",
            "event_at": request["event_at"].isoformat(),
            "actual_contract": request["actual_contract"].upper(),
            "reasoning_basis": {
                key: basis[key]
                for key in (
                    "baseline",
                    "mode",
                    "outcome",
                    "reason",
                    "imbalance",
                    "minimum_imbalance",
                    "proposed_direction",
                    "execution_authority",
                    "simulation_order_created",
                    "real_order_routing",
                )
            },
        }
        self.events = [*self.events, event][-self.limit :]
        atomic_json(self.path, {"schema": "arch008-derived-monitor-journal/1", "events": self.events})
        return event


def atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    temporary.replace(path)


def monitor_allocations(config: dict[str, Any]) -> dict[str, str]:
    """Eight config-owned varieties; source grants separately admit each stream.

    Existing LH/I simulation varieties cannot overlap this research watcher.
    Listed-contract syntax follows the shared provider identity boundary.
    """
    if (
        config.get("schema") != "arch008-local-research-monitor/1"
        or config.get("research_only") is not True
        or config.get("execution_authority") is not False
        or config.get("real_routing_enabled") is not False
    ):
        raise ValueError("EXPLICIT_RESEARCH_MONITOR_CONFIG_REQUIRED")
    rows = config.get("allocations")
    if not isinstance(rows, list) or len(rows) != 8:
        raise ValueError("EIGHT_EXACT_RESEARCH_ALLOCATIONS_REQUIRED")
    result = {}
    varieties = set()
    for row in rows:
        symbol, contract = row["symbol"], row["actual_contract"]
        if not isinstance(symbol, str) or not isinstance(contract, str):
            raise ValueError("EXACT_RESEARCH_ALLOCATION_INVALID")
        exchange, variety, is_main = _identity(symbol)
        if is_main or symbol.upper() != contract or symbol in result:
            raise ValueError("EXACT_RESEARCH_ALLOCATION_INVALID")
        if not 1 <= int(symbol[-2:]) <= 12:
            raise ValueError("EXACT_RESEARCH_ALLOCATION_INVALID")
        scope = exchange.value + "." + variety
        if scope in {"DCE.LH", "DCE.I"} or scope in varieties:
            raise ValueError("RESEARCH_UNIVERSE_SCOPE_MISMATCH")
        varieties.add(scope)
        result[symbol] = contract
    if len(varieties) != 8 or len(set(result.values())) != 8:
        raise ValueError("RESEARCH_UNIVERSE_SCOPE_MISMATCH")
    return result


class ResearchMarketMonitor:
    """Read-only local intake and latest health; quote prices remain in RAM."""

    def __init__(self, config: dict[str, Any], directory: Path, *, started_at: datetime) -> None:
        self._lock = RLock()
        self.allocations = monitor_allocations(config)
        self.directory = directory
        self.started_at = started_at
        self.states: dict[str, dict[str, Any]] = {
            contract: {"source_status": "WAITING_FOR_SOURCE", "accepted_updates": 0}
            for contract in self.allocations.values()
        }
        journal = DerivedMonitorJournal(directory / "observations.json")
        self.pilot = RamResearchPilot(
            journal,  # type: ignore[arg-type]
            started_at=started_at,
            decision_interval_seconds=60,
            max_contracts=8,
        )
        for event in journal.list_events(limit=1000):
            state = self.states.get(event["actual_contract"])
            if state is not None and "last_observation" not in state:
                basis = event["reasoning_basis"]
                state["last_observation"] = {
                    "observed_at": event["event_at"],
                    **{
                        key: basis[key]
                        for key in ("outcome", "reason", "proposed_direction", "imbalance", "execution_authority")
                    },
                }
        self.write_health(started_at)

    def source_status(self, symbol: str, status: str, now: datetime) -> None:
        with self._lock:
            self._source_status(symbol, status, now)

    def _source_status(self, symbol: str, status: str, now: datetime) -> None:
        if symbol not in self.allocations:
            raise ValueError("UNALLOCATED_RESEARCH_SYMBOL")
        self.states[self.allocations[symbol]]["source_status"] = status
        self.write_health(now)

    def observe(self, fact: TqQuoteFact) -> dict[str, Any] | None:
        with self._lock:
            return self._observe(fact)

    def _observe(self, fact: TqQuoteFact) -> dict[str, Any] | None:
        contract = fact.actual_contract.upper()
        if self.allocations.get(fact.requested_symbol) != contract:
            raise ValueError("UNALLOCATED_RESEARCH_CONTRACT")
        result = self.pilot.observe(fact)
        state = self.states[contract]
        state.update(
            source_status="SOURCE_CURRENT",
            source_time=fact.source_time.isoformat(),
            acquired_at=fact.acquired_at.isoformat(),
            accepted_updates=state["accepted_updates"] + 1,
        )
        if result is not None:
            basis = result["event"]["reasoning_basis"]
            state["last_observation"] = {
                "observed_at": fact.acquired_at.isoformat(),
                "outcome": result["outcome"],
                "reason": result["reason"],
                "proposed_direction": basis["proposed_direction"],
                "imbalance": basis["imbalance"],
                "execution_authority": False,
            }
        if result is not None:
            self.write_health(fact.acquired_at)
        return None if result is None else {key: result[key] for key in ("actual_contract", "outcome", "reason")}

    def write_health(self, now: datetime, *, status: str = "RUNNING") -> None:
        with self._lock:
            self._write_health(now, status=status)

    def _write_health(self, now: datetime, *, status: str) -> None:
        atomic_json(
            self.directory / "health.json",
            {
                "schema": "arch008-local-research-monitor-health/1",
                "status": status,
                "started_at": self.started_at.isoformat(),
                "updated_at": now.isoformat(),
                "research_only": True,
                "execution_authority": False,
                "model_calls": 0,
                "simulation_orders": 0,
                "real_routing_enabled": False,
                "raw_quotes_persisted": False,
                "markets": self.states,
            },
        )


def local_watch_cutoff(now: datetime) -> datetime | None:
    """Pin today's 23:00 cutoff during the weekday Beijing observation window."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("WATCH_CLOCK_REQUIRES_TIMEZONE")
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    if local.weekday() >= 5 or not 9 <= local.hour < 23:
        return None
    return datetime.combine(local.date(), time(23), tzinfo=local.tzinfo)
