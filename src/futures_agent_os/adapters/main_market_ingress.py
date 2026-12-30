"""Thread-safe qualified RAM market port for the existing internal Main runtime."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from threading import RLock
from typing import Any

from futures_agent_os.agent_orchestration.arch_shadow import CalendarEvent, digest, utc
from futures_agent_os.reference_market_data import MarketSnapshot, SessionPhase, SnapshotPurpose
from futures_agent_os.reference_market_data.market_snapshots import _observation_content_sha256
from futures_agent_os.shared_kernel import RecordedAt
from .quote_review_path import QuoteReviewPath

type _Sample = tuple[tuple[str, str, datetime, datetime], datetime, MarketSnapshot]


class MainMarketIngress:
    """Publish current immutable Q4 facts; checkpoints preserve selected inputs."""

    def __init__(
        self,
        *,
        account_id: str,
        decision_scope: str,
        instruments: tuple[str, ...],
        quote_path: QuoteReviewPath | None = None,
    ) -> None:
        if not instruments or len(instruments) != len(set(instruments)):
            raise ValueError("Main ingress requires unique exact instruments")
        self.account_id, self.decision_scope = account_id, decision_scope
        self.instruments = frozenset(instruments)
        self._snapshots: dict[str, deque[MarketSnapshot]] = {}
        self._research: dict[str, deque[_Sample]] = {}
        self._lock = RLock()
        self._quote_path = quote_path

    def publish(self, snapshot: MarketSnapshot) -> None:
        instrument = snapshot.rule_resolution.rule.instrument.reference_id
        if instrument not in self.instruments or snapshot.eligible_for(SnapshotPurpose.EXECUTION) is not None:
            raise ValueError("Main ingress requires an in-scope execution-qualified snapshot")
        with self._lock:
            history = self._snapshots.setdefault(instrument, deque(maxlen=3))
            if history and snapshot.as_of.value < history[-1].as_of.value:
                raise ValueError("Main ingress source publication moved backwards")
            history.append(snapshot)
            if self._quote_path is not None:
                self._quote_path.observe(instrument, snapshot)
            # Latest actual observed snapshot in each UTC minute, not a trade
            # bar or the frozen experiment's minute-boundary observation clock.
            phase = self._phase(snapshot)
            if phase is not None:
                samples = self._research.setdefault(instrument, deque(maxlen=16))
                minute = utc(snapshot.as_of.value).replace(second=0, microsecond=0)
                if samples and samples[-1][0] != phase:
                    samples.clear()
                if samples and samples[-1][1] == minute:
                    samples[-1] = (phase, minute, snapshot)
                else:
                    samples.append((phase, minute, snapshot))

    @staticmethod
    def _phase(snapshot: MarketSnapshot) -> tuple[str, str, datetime, datetime] | None:
        resolution = snapshot.trading_date_resolution
        for session in resolution.schedule.sessions:
            for phase in session.phases:
                start, end = utc(phase.starts_at.value), utc(phase.ends_at.value)
                if phase.phase is SessionPhase.CONTINUOUS and start <= utc(snapshot.as_of.value) < end:
                    return (str(resolution.trading_date), session.name, start, end)
        return None

    def _research_window(
        self, event: CalendarEvent, cutoff: datetime, samples: tuple[_Sample, ...] | None = None
    ) -> dict[str, object]:
        expected = (event.trading_date, event.session, utc(event.phase_start), utc(event.phase_end))
        if samples is None:
            with self._lock:
                samples = tuple(self._research.get(event.instrument, ()))
        records = []
        minutes = []
        for phase, minute, snapshot in samples:
            if phase != expected or not cutoff - timedelta(minutes=16) <= snapshot.as_of.value <= cutoff:
                continue
            observations = sorted(snapshot.active_observations, key=lambda row: row.event_time.value, reverse=True)
            eligible = [
                row
                for row in observations
                if row.bid_price is not None
                and row.ask_price is not None
                and row.available_time.value <= snapshot.as_of.value
                and event.phase_start <= row.event_time.value <= snapshot.as_of.value
                and timedelta(0) <= snapshot.as_of.value - row.event_time.value <= timedelta(seconds=30)
            ]
            if not eligible:
                continue
            row = eligible[0]
            assert row.bid_price is not None and row.ask_price is not None
            records.append(
                {
                    "snapshot_id": str(snapshot.snapshot_id),
                    "snapshot_sha256": snapshot.expected_content_sha256,
                    "observation_sha256": _observation_content_sha256(row),
                    "source_ref": row.source.source_ref,
                    "event_time": row.event_time.value.isoformat(),
                    "available_time": row.available_time.value.isoformat(),
                    "as_of": snapshot.as_of.value.isoformat(),
                    "sample_minute": minute.isoformat(),
                    "bid_price": str(row.bid_price.amount),
                    "ask_price": str(row.ask_price.amount),
                    "bid_size": None if row.bid_size is None else str(row.bid_size.amount),
                    "ask_size": None if row.ask_size is None else str(row.ask_size.amount),
                }
            )
            minutes.append(minute)
        gaps = sum(max(0, int((right - left).total_seconds() // 60) - 1) for left, right in zip(minutes, minutes[1:]))
        return {
            "schema_version": "arch008-live-quote-window/1",
            "records": records,
            "instrument": event.instrument,
            "trading_date": event.trading_date,
            "session": event.session,
            "window_start": records[0]["as_of"] if records else None,
            "window_end": records[-1]["as_of"] if records else None,
            "requested_cutoff": cutoff.isoformat(),
            "max_window_minutes": 16,
            "sampling": "LATEST_ACTUALLY_OBSERVED_ELIGIBLE_QUOTE_PER_UTC_MINUTE; current minute partial",
            "status": "WARMUP" if len(records) < 2 else "PARTIAL_WITH_GAPS" if gaps else "PARTIAL_SAMPLED_WINDOW",
            "missing_minute_buckets": gaps,
            "max_records": 16,
            "coverage": "RAM_ONLY_BOUNDED_CURRENT_CONTINUOUS_SESSION; restart/session resets; older records evicted",
            "complete_tick_path": False,
            "frozen_experiment_clock_satisfied": False,
            "is_trade_bar": False,
            "has_volume_or_open_interest": False,
            "execution_authority": False,
            "historical_quote_semantics": "Qualified at original as_of only; not current execution Q4 or a complete opportunity/exit path",
        }

    def _current_unlocked(self, instrument: str, at: RecordedAt) -> MarketSnapshot | None:
        snapshot = next(
            (item for item in reversed(self._snapshots.get(instrument, ())) if item.as_of.value <= at.value), None
        )
        if snapshot is None or not timedelta(0) <= at.value - snapshot.as_of.value <= timedelta(seconds=30):
            return None
        return snapshot

    def current(self, instrument: str, at: RecordedAt) -> MarketSnapshot | None:
        with self._lock:
            return self._current_unlocked(instrument, at)

    def maybe_current_snapshots(
        self, instruments: tuple[str, ...], cutoff: RecordedAt
    ) -> tuple[MarketSnapshot | None, ...]:
        """Atomically read every requested source, preserving missing slots."""
        with self._lock:
            return tuple(self._current_unlocked(instrument, cutoff) for instrument in instruments)

    def current_snapshots(self, instruments: tuple[str, ...], cutoff: RecordedAt) -> tuple[MarketSnapshot, ...]:
        """Read the latest visible immutable Q4 for each configured instrument at one cutoff."""
        snapshots = self.maybe_current_snapshots(instruments, cutoff)
        if any(snapshot is None for snapshot in snapshots):
            return ()
        return tuple(snapshot for snapshot in snapshots if snapshot is not None)

    def events(self, instrument: str, now: datetime) -> tuple[CalendarEvent, ...]:
        snapshot = self.current(instrument, RecordedAt.from_datetime(now))
        if snapshot is None:
            return ()
        resolution = snapshot.trading_date_resolution
        for session in resolution.schedule.sessions:
            for phase in session.phases:
                start, end = utc(phase.starts_at.value), utc(phase.ends_at.value)
                if phase.phase is not SessionPhase.CONTINUOUS or not start <= utc(now) < end:
                    continue
                # Event identity comes from the explicit occurrence, not from
                # each quote's newly materialized calendar publication hash.
                identity = {
                    "instrument": instrument,
                    "trading_date": str(resolution.trading_date),
                    "session": session.name,
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "source": resolution.schedule.provenance.source_ref,
                }
                elapsed = int((utc(now) - start).total_seconds())
                due = start + timedelta(seconds=(elapsed // 600) * 600)
                return (
                    CalendarEvent(
                        self.account_id,
                        self.decision_scope,
                        instrument,
                        str(resolution.trading_date),
                        digest(identity),
                        1,
                        session.name,
                        start,
                        end,
                        due,
                        resolution.schedule.provenance.source_ref,
                    ),
                )
        return ()

    def projection(self, connection: Any, event: CalendarEvent, cutoff: datetime) -> dict[str, object]:
        if (
            event.account_id != self.account_id
            or event.decision_scope != self.decision_scope
            or event.instrument not in self.instruments
        ):
            raise ValueError("Main market projection differs from configured account/scope")
        # Freeze both views under the same lock, then serialize outside it. A newer
        # publication can already have replaced the cutoff minute in the ring.
        # Use only the actual eligible Q4 retained for that exact minute/phase.
        with self._lock:
            snapshot = self._current_unlocked(event.instrument, RecordedAt.from_datetime(cutoff))
            samples = tuple(self._research.get(event.instrument, ()))
            if self._quote_path is not None and snapshot is not None:
                self._quote_path.start(event.instrument, cutoff, snapshot, self._snapshots[event.instrument])
        if snapshot is not None:
            selected_minute = utc(snapshot.as_of.value).replace(second=0, microsecond=0)
            selected_phase = self._phase(snapshot)
            samples = tuple(
                (phase, minute, snapshot)
                if phase == selected_phase and minute == selected_minute and item.as_of.value > cutoff
                else (phase, minute, item)
                for phase, minute, item in samples
            )
        records = []
        simulation_rule = None
        if snapshot is not None and str(snapshot.trading_date_resolution.trading_date) == event.trading_date:
            from futures_agent_os.reference_market_data.proposal_reference import (
                simulation_rule_inputs,
            )

            simulation_rule = simulation_rule_inputs(snapshot)
            for observation in sorted(
                snapshot.active_observations, key=lambda item: item.event_time.value, reverse=True
            )[0:3]:
                if observation.bid_price is None or observation.ask_price is None:
                    continue
                if observation.available_time.value > cutoff or observation.event_time.value > cutoff:
                    raise ValueError("Main RAM source contains future observations")
                records.append(
                    {
                        "snapshot_id": str(snapshot.snapshot_id),
                        "snapshot_sha256": snapshot.expected_content_sha256,
                        "observation_sha256": _observation_content_sha256(observation),
                        "source_ref": observation.source.source_ref,
                        "event_time": observation.event_time.value.isoformat(),
                        "available_time": observation.available_time.value.isoformat(),
                        "as_of": snapshot.as_of.value.isoformat(),
                        "processed_at": snapshot.as_of.value.isoformat(),
                        "bid_price": str(observation.bid_price.amount),
                        "ask_price": str(observation.ask_price.amount),
                        "bid_size": None if observation.bid_size is None else str(observation.bid_size.amount),
                        "ask_size": None if observation.ask_size is None else str(observation.ask_size.amount),
                    }
                )
        return {
            "quote_records": records,
            **({"proposal_simulation_rule": simulation_rule} if simulation_rule is not None else {}),
            "research_quote_window": self._research_window(event, cutoff, samples),
            "source": "qualified_ram_q4_bid_ask_quotes",
            "quality_level": "Q4_EXECUTION",
            "purpose": "RESEARCH",
            "is_trade_bar": False,
            "has_volume_or_open_interest": False,
            "quote_flags_scope": "quote_records_only",
            "execution_authority": False,
        }
