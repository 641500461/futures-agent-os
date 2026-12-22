"""Selected source records committed beside Main-owned simulation effects."""

from __future__ import annotations

from dataclasses import dataclass
from collections import deque
from collections.abc import Mapping, Iterator
from threading import RLock
import json
from sqlalchemy import text
from futures_agent_os.reference_market_data import StoredDataset, MarketSnapshot

from futures_agent_os.decision.trade_contracts import _canonical_value
import hashlib


class MainMarketDatasetCache(Mapping[str, tuple[StoredDataset, ...]]):
    """Reserve three selected source windows per configured exact contract.

    Busy contracts cannot evict another market's current Q4 source lineage.
    """

    def __init__(self, instruments: tuple[str, ...]) -> None:
        if not instruments or len(instruments) != len(set(instruments)):
            raise ValueError("DATASET_CACHE_REQUIRES_UNIQUE_EXACT_INSTRUMENTS")
        self._history: dict[str, deque[str]] = {instrument: deque() for instrument in instruments}
        self._datasets: dict[str, tuple[StoredDataset, ...]] = {}
        self._lock = RLock()

    def record(self, snapshot: MarketSnapshot, datasets: tuple[StoredDataset, ...]) -> None:
        instrument = snapshot.rule_resolution.rule.instrument.reference_id
        key = str(snapshot.snapshot_id)
        with self._lock:
            if instrument not in self._history:
                raise ValueError("DATASET_CACHE_INSTRUMENT_OUTSIDE_SCOPE")
            history = self._history[instrument]
            if key not in history:
                if len(history) == 3:
                    self._datasets.pop(history.popleft())
                history.append(key)
            self._datasets[key] = datasets

    def __getitem__(self, key: str) -> tuple[StoredDataset, ...]:
        with self._lock:
            return self._datasets[key]

    def __iter__(self) -> Iterator[str]:
        with self._lock:
            return iter(tuple(self._datasets))

    def __len__(self) -> int:
        with self._lock:
            return len(self._datasets)


@dataclass
class MainMarketEvidence:
    latest_datasets: Mapping[str, tuple[StoredDataset, ...]]

    @staticmethod
    def initialize(connection):
        connection.execute(
            text("""CREATE TABLE IF NOT EXISTS fao.maint004_market_evidence (
            event_id TEXT PRIMARY KEY, instrument TEXT NOT NULL,
            event_at TIMESTAMPTZ NOT NULL, payload JSONB NOT NULL)""")
        )

    def __call__(self, connection, snapshot, now, changes):
        if not changes.get("fills") and not changes.get("reductions") and not changes.get("selected_by"):
            return
        contract = snapshot.rule_resolution.rule.instrument.reference_id
        payload = {
            "mode": "MAIN_MANAGED_LOCAL_SIMULATION",
            "instrument": contract,
            "snapshot": _canonical_value(snapshot),
            "changes": _canonical_value(changes),
            "source_datasets": [
                {"manifest": _canonical_value(dataset.manifest), "content": dataset.content.decode("utf-8")}
                for dataset in self.latest_datasets.get(str(snapshot.snapshot_id), ())
            ],
        }
        payload = json.loads(json.dumps(payload, default=str))
        key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        connection.execute(
            text("""INSERT INTO fao.maint004_market_evidence
            (event_id,instrument,event_at,payload) VALUES(:id,:instrument,:at,CAST(:payload AS jsonb))
            ON CONFLICT(event_id) DO NOTHING"""),
            {"id": key, "instrument": contract, "at": now.value, "payload": json.dumps(payload)},
        )
