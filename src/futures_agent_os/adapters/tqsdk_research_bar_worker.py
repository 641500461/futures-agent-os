"""Durable configured bar acquisition, independent of research/model execution.

Only bounded kline acquisitions and canonical research publication are available.
A local singleton lock and atomically replaced checkpoint recover publication
without refetching a pending immutable dataset. No quote/tick stream is retained.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

from sqlalchemy import Engine

from futures_agent_os.adapters.tqsdk_calendar_release import load_tq_trading_calendar
from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument, research_registry
from futures_agent_os.adapters.tqsdk_research_bars import aware, publish_research_bars, validate_grant
from futures_agent_os.reference_market_data import (
    DatasetLayer,
    LocalFileDataStore,
    SessionPhase,
    TradingDateService,
    TradingCalendar,
)
from futures_agent_os.shared_kernel import EntityId, Failure, Price, RecordedAt, ShanghaiTimestamp

SCHEMA = "tqsdk-research-bar-worker/1"
TRADING_DAY = 86400
# Twelve published sessions supply the preceding complete trading week.
# The thirteenth, forming row is only a witness for daily closure.
DAILY_SOURCE_LENGTH = 13


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("BAR_WORKER_JSON_OBJECT_REQUIRED")
    return value


def validate_config(config: dict[str, Any], now: datetime, *, allow_expired: bool = False) -> None:
    if (
        set(config)
        != {"schema_version", "credentials_file", "root", "state_file", "effective_until", "poll_seconds", "targets"}
        or config["schema_version"] != SCHEMA
    ):
        raise ValueError("EXACT_BAR_WORKER_CONFIG_REQUIRED")
    if aware(now) >= RecordedAt.parse(config["effective_until"]).value and not allow_expired:
        raise ValueError("BAR_WORKER_CONFIG_EXPIRED")
    if type(config["poll_seconds"]) is not int or not 5 <= config["poll_seconds"] <= 300:
        raise ValueError("BOUNDED_BAR_WORKER_POLL_REQUIRED")
    for key in ("credentials_file", "root", "state_file"):
        if not isinstance(config[key], str) or not Path(config[key]).is_absolute():
            raise ValueError("ABSOLUTE_BAR_WORKER_PATH_REQUIRED")
    targets = config["targets"]
    if not isinstance(targets, list) or not 1 <= len(targets) <= 20:
        raise ValueError("BOUNDED_BAR_WORKER_TARGETS_REQUIRED")
    seen = set()
    for target in targets:
        if set(target) != {
            "instrument",
            "grant_file",
            "reference_file",
            "calendar_file",
            "calendar_sha256",
            "durations_seconds",
            "data_length",
            "timeout_seconds",
        }:
            raise ValueError("EXACT_BAR_WORKER_TARGET_REQUIRED")
        parse_instrument(target["instrument"])
        if target["instrument"] in seen:
            raise ValueError("UNIQUE_BAR_WORKER_TARGET_REQUIRED")
        seen.add(target["instrument"])
        for key in ("grant_file", "reference_file", "calendar_file"):
            if not isinstance(target[key], str) or not Path(target[key]).is_absolute():
                raise ValueError("ABSOLUTE_BAR_WORKER_PATH_REQUIRED")
        periods = target["durations_seconds"]
        if (
            not isinstance(periods, list)
            or not periods
            or any(type(p) is not int or not (p == TRADING_DAY or (60 <= p <= 3600 and p % 60 == 0)) for p in periods)
            or len(periods) != len(set(periods))
        ):
            raise ValueError("EXPLICIT_BOUNDED_BAR_WORKER_PERIODS_REQUIRED")
        if (
            type(target["data_length"]) is not int
            or not 3 <= target["data_length"] <= 1000
            or type(target["timeout_seconds"]) is not int
            or not 5 <= target["timeout_seconds"] <= 120
        ):
            raise ValueError("BOUNDED_BAR_WORKER_CAPTURE_REQUIRED")
        digest = target["calendar_sha256"]
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("PINNED_BAR_WORKER_CALENDAR_REQUIRED")


def load_calendar(target: dict[str, Any], now: datetime) -> TradingCalendar:
    instrument = parse_instrument(target["instrument"])
    raw = Path(target["calendar_file"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != target["calendar_sha256"]:
        raise ValueError("EXACT_PINNED_CALENDAR_REQUIRED")
    value = json.loads(raw)
    value["schedules"] = [s for s in value["schedules"] if s["variety"] == instrument.variety.reference_id]
    value["closures"] = [c for c in value["closures"] if c["exchange"] == instrument.exchange.value]
    value["reference_events"] = [e for e in value["reference_events"] if e["exchange"] == instrument.exchange.value]
    with tempfile.TemporaryDirectory(prefix="bar-worker-calendar-") as temporary:
        scoped = Path(temporary) / "calendar.json"
        scoped.write_text(json.dumps(value))
        return load_tq_trading_calendar(
            scoped,
            instrument_registry=research_registry(instrument, RecordedAt.from_datetime(now)),
            as_of=RecordedAt.from_datetime(now),
        )


def _validate_inputs(target: dict[str, Any], now: datetime) -> None:
    validate_grant(read_json(Path(target["grant_file"])), now, instrument=target["instrument"])
    reference = read_json(Path(target["reference_file"]))
    if (
        set(reference) != {"instrument", "tick_size", "reference_ref", "acquired_at"}
        or reference["instrument"] != target["instrument"]
        or not reference["reference_ref"]
        or RecordedAt.parse(reference["acquired_at"]).value > aware(now)
    ):
        raise ValueError("EXACT_VISIBLE_RESEARCH_REFERENCE_REQUIRED")
    if Decimal(str(Price(**reference["tick_size"]).amount)) <= 0:
        raise ValueError("POSITIVE_RESEARCH_TICK_REQUIRED")


def _continuous_day(target: dict[str, Any], now: datetime) -> tuple[int, datetime] | None:
    """Exchange trading day and its last session boundary, including night sessions."""
    calendar = load_calendar(target, now)
    target_id = parse_instrument(target["instrument"])
    varieties = {s.variety for s in calendar.schedules if s.variety.reference_id == target_id.variety.reference_id}
    if len(varieties) != 1:
        raise ValueError("EXACT_INSTRUMENT_CALENDAR_REQUIRED")
    resolved = TradingDateService(calendar).resolve(
        next(iter(varieties)),
        ShanghaiTimestamp.from_datetime(aware(now).astimezone(ZoneInfo("Asia/Shanghai"))),
        RecordedAt.from_datetime(now),
    )
    if isinstance(resolved, Failure) or resolved.phase is not SessionPhase.CONTINUOUS:
        return None
    end = max(p.ends_at.value for s in resolved.schedule.sessions for p in s.phases)
    return resolved.trading_date.value.toordinal(), end


def preflight(target: dict[str, Any], now: datetime) -> bool:
    """Rights/reference/PIT calendar checks before credentials or network access."""
    _validate_inputs(target, now)
    return _continuous_day(target, now) is not None


def _daily_successor(root: Path, dataset_id: str, instrument: str) -> int:
    """A late provider update must not consume the new trading day's only acquisition."""
    stored = LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT).get(EntityId.parse(dataset_id))
    data = json.loads(stored.content)
    if data["duration_seconds"] != TRADING_DAY or data["instrument"] != instrument:
        raise ValueError("DAILY_CAPTURE_SCOPE_MISMATCH")
    return date.fromisoformat(data["bars"][-1]["next_trading_date"]).toordinal()


def atomic_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(state, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def singleton(state_file: Path) -> Iterator[None]:
    state_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with state_file.with_suffix(state_file.suffix + ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("BAR_WORKER_ALREADY_RUNNING") from None
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def capture(
    config: dict[str, Any], target: dict[str, Any], duration: int, previous_dataset_id: str | None = None
) -> str | None:
    script = Path(__file__).resolve().parents[3] / "scripts" / "capture_tqsdk_research_bars.py"
    command = [
        sys.executable,
        str(script),
        "--instrument",
        target["instrument"],
        "--grant-file",
        target["grant_file"],
        "--credentials-file",
        config["credentials_file"],
        "--reference-file",
        target["reference_file"],
        "--calendar-file",
        target["calendar_file"],
        "--calendar-sha256",
        target["calendar_sha256"],
        "--root",
        config["root"],
        "--no-publish",
        "--duration-seconds",
        str(duration),
        "--data-length",
        str(min(DAILY_SOURCE_LENGTH, target["data_length"]) if duration == TRADING_DAY else target["data_length"]),
        "--timeout-seconds",
        str(target["timeout_seconds"]),
    ]
    if previous_dataset_id:
        command += ["--skip-unchanged-dataset", previous_dataset_id]
    # The inner CLI watchdog includes login/initial serial; outer also bounds process cleanup.
    result = subprocess.run(command, capture_output=True, text=True, timeout=target["timeout_seconds"] + 10)
    if result.returncode:
        raise ValueError("BOUNDED_BAR_CAPTURE_FAILED")
    output = json.loads(result.stdout.strip().splitlines()[-1])
    if output.get("status") == "UNCHANGED_CLOSED_RESEARCH_BARS":
        if output.get("dataset_id") != previous_dataset_id:
            raise ValueError("UNCHANGED_BAR_RECEIPT_MISMATCH")
        return None
    if output.get("status") != "RESEARCH_BARS_CAPTURED_NOT_PUBLISHED":
        raise ValueError("BAR_CAPTURE_RECEIPT_REQUIRED")
    return str(EntityId.parse(output["dataset_id"]))


class BarWorker:
    def __init__(
        self,
        config: dict[str, Any],
        engine: Engine | None,
        *,
        capture_fn: Callable[[dict[str, Any], dict[str, Any], int, str | None], str | None] = capture,
        preflight_fn: Callable[[dict[str, Any], datetime], bool] | None = None,
        publish_fn: Callable[[str, dict[str, Any], int], None] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.config, self.engine = config, engine
        self.capture_fn, self.preflight_fn = capture_fn, preflight_fn
        self.publish_fn = publish_fn or self._publish
        self.clock = clock
        self.state_path = Path(config["state_file"])
        self._daily: dict[str, tuple[str, datetime, datetime, int]] = {}

    def _slot(self, target: dict[str, Any], now: datetime, duration: int, completed: int) -> int | None:
        if duration != TRADING_DAY:
            slot = int(now.timestamp()) // duration
            return slot if slot <= completed or (self.preflight_fn or preflight)(target, now) else None
        # A completed slot may suppress redundant reads of the pinned calendar.
        # Never use the cache to authorize a capture, including after a retry.
        key = target["instrument"]
        prior = self._daily.get(key)
        if prior:
            pin, start, end, slot = prior
            if pin == target["calendar_sha256"] and start <= now < end and slot <= completed:
                return slot
        _validate_inputs(target, now)
        window = _continuous_day(target, now)
        if window is None or (self.preflight_fn is not None and not self.preflight_fn(target, now)):
            return None
        slot, end = window
        self._daily[key] = target["calendar_sha256"], now, end, slot
        return slot

    def _publish(self, dataset_id: str, target: dict[str, Any], duration: int) -> None:
        root = Path(self.config["root"])
        manifest = LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT).get(EntityId.parse(dataset_id)).manifest
        if manifest.instrument_universe != (target["instrument"],):
            raise ValueError("BAR_WORKER_PENDING_SCOPE_MISMATCH")
        payload = json.loads(LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT).get(manifest.dataset_id).content)
        if payload["duration_seconds"] != duration:
            raise ValueError("BAR_WORKER_PENDING_PERIOD_MISMATCH")
        if self.engine is None:
            raise ValueError("EXPLICIT_PUBLICATION_ENGINE_REQUIRED")
        with self.engine.begin() as connection:
            publish_research_bars(connection, root, manifest)

    def tick(self, now: datetime) -> list[dict[str, Any]]:
        validate_config(self.config, now)
        state = read_json(self.state_path) if self.state_path.exists() else {"schema_version": SCHEMA, "jobs": {}}
        if (
            set(state) != {"schema_version", "jobs"}
            or state["schema_version"] != SCHEMA
            or not isinstance(state["jobs"], dict)
        ):
            raise ValueError("BAR_WORKER_CHECKPOINT_INVALID")
        results = []
        for target in self.config["targets"]:
            for duration in target["durations_seconds"]:
                key = f"{target['instrument']}:{duration}"
                job = state["jobs"].setdefault(key, {})
                result = {"instrument": target["instrument"], "duration_seconds": duration}
                try:
                    job_now = aware(self.clock())
                    validate_config(self.config, job_now)
                    # Current grant validity is also required for recovery publication.
                    validate_grant(read_json(Path(target["grant_file"])), job_now, instrument=target["instrument"])
                    if job.get("pending_dataset_id"):
                        self.publish_fn(job["pending_dataset_id"], target, duration)
                        job["completed_slot"] = job.pop("pending_slot")
                        job["dataset_id"] = job.pop("pending_dataset_id")
                        atomic_state(self.state_path, state)
                        results.append({**result, "status": "RECOVERED_PUBLICATION", "dataset_id": job["dataset_id"]})
                        continue
                    completed = job.get("completed_slot", -1)
                    slot = self._slot(target, job_now, duration, completed)
                    if slot is None:
                        results.append({**result, "status": "OUTSIDE_VERIFIED_CONTINUOUS_PHASE"})
                        continue
                    if completed >= slot:
                        results.append({**result, "status": "ALREADY_CAPTURED"})
                        continue
                    if job_now.timestamp() - job.get("attempted_at", 0) < max(30, self.config["poll_seconds"]):
                        results.append({**result, "status": "RETRY_BACKOFF"})
                        continue
                    job["attempted_at"] = job_now.timestamp()
                    atomic_state(self.state_path, state)
                    # Previous captures, recovery commits and even local fsync may
                    # cross a phase/expiry boundary. Reassess immediately before
                    # launching this independently bounded acquisition.
                    capture_now = aware(self.clock())
                    validate_config(self.config, capture_now)
                    slot = self._slot(target, capture_now, duration, completed)
                    if slot is None:
                        results.append(
                            {
                                **result,
                                "status": "OUTSIDE_VERIFIED_CONTINUOUS_PHASE",
                                "assessed_at": capture_now.isoformat(),
                            }
                        )
                        continue
                    if completed >= slot:
                        results.append({**result, "status": "ALREADY_CAPTURED"})
                        continue
                    dataset_id = self.capture_fn(self.config, target, duration, job.get("dataset_id"))
                    if duration == TRADING_DAY:
                        observed = dataset_id or job.get("dataset_id")
                        if (
                            not observed
                            or _daily_successor(Path(self.config["root"]), observed, target["instrument"]) != slot
                        ):
                            raise ValueError("DAILY_SUCCESSOR_NOT_YET_CURRENT")
                    if dataset_id is None:
                        if not job.get("dataset_id"):
                            raise ValueError("UNCHANGED_BAR_REQUIRES_PRIOR_DATASET")
                        job["completed_slot"] = slot
                        atomic_state(self.state_path, state)
                        results.append({**result, "status": "UNCHANGED_CLOSED_BARS", "dataset_id": job["dataset_id"]})
                        continue
                    job.update(pending_dataset_id=dataset_id, pending_slot=slot)
                    atomic_state(self.state_path, state)
                    validate_config(self.config, aware(self.clock()))
                    self.publish_fn(dataset_id, target, duration)
                    job["completed_slot"] = job.pop("pending_slot")
                    job["dataset_id"] = job.pop("pending_dataset_id")
                    atomic_state(self.state_path, state)
                    results.append({**result, "status": "PUBLISHED", "dataset_id": dataset_id})
                except Exception as error:
                    results.append({**result, "status": "FAILED_CLOSED", "error_type": type(error).__name__})
        return results
