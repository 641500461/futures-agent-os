"""GROK-007 operator shapes, report cutoff clock, and launchd control sequencing."""

from __future__ import annotations

import json
import plistlib
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from futures_agent_os.adapters.grok_operations import digest, report_cutoff
from futures_agent_os.adapters.grok_weekly_comparison import _latest_saturday, weekly_cutoff
from futures_agent_os.adapters.grok_service_control import (
    LaunchdServiceControl,
    ServiceControlError,
    database_identity,
)

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "schemas" / "grok-operator-v1.json").read_text(encoding="utf-8")
)


def _validator(definition: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": f"#/$defs/{definition}", "$defs": SCHEMA["$defs"]})


def test_daily_report_claim_checkin_and_acknowledgement_shapes_are_closed():
    claim = _validator("workClaim")
    claim.validate({"kind": "DAILY_REPORT"})
    assert not claim.is_valid({"kind": "WEEKLY_COMPARISON"})
    checkin = _validator("routineCheckin")
    checkin.validate({"state_digest": "a" * 64, "notified": False})
    assert not checkin.is_valid({"state_digest": "a" * 64, "notified": "no"})
    assert not checkin.is_valid({"state_digest": "a" * 64, "notified": True, "interval": 1})
    ack = _validator("dailyReportOutcome")
    valid = {
        "work_id": "agent_work_task_00000000-0000-7000-8000-000000000000",
        "claim_request_id": "claim-report-1",
        "outcome": {"report_sha256": "b" * 64, "summary": "No fills; account unchanged"},
    }
    ack.validate(valid)
    assert not ack.is_valid(dict(valid, outcome={"summary": "missing digest"}))


def test_weekly_comparison_cutoff_is_saturday_1000_shanghai():
    _validator("workClaim").validate({"kind": "STRATEGY_COMPARISON"})
    assert weekly_cutoff(date(2026, 9, 26)) == datetime(2026, 9, 26, 2, 0, tzinfo=UTC)
    assert _latest_saturday(datetime(2026, 9, 26, 1, 59, tzinfo=UTC)) == date(2026, 9, 19)
    assert _latest_saturday(datetime(2026, 9, 26, 2, 0, tzinfo=UTC)) == date(2026, 9, 26)
    assert _latest_saturday(datetime(2026, 9, 28, 1, 0, tzinfo=UTC)) == date(2026, 9, 26)


def test_report_cutoff_is_1530_shanghai_and_digest_ignores_key_order():
    assert report_cutoff(date(2026, 9, 28)) == datetime(2026, 9, 28, 7, 30, tzinfo=UTC)
    assert digest({"b": [1, {"c": None}], "a": "x"}) == digest({"a": "x", "b": [1, {"c": None}]})
    assert digest({"a": ["x"]}) != digest({"a": ["y"]})


class _Launchctl:
    def __init__(self, loaded: bool, running: bool, fail: str | None = None) -> None:
        self.loaded, self.running, self.fail = loaded, running, fail
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[1] == self.fail:
            return subprocess.CompletedProcess(argv, 5, "", "")
        if argv[1] == "print":
            if not self.loaded:
                return subprocess.CompletedProcess(argv, 113, "", "")
            state = "running\n\tpid = 77" if self.running else "not running"
            return subprocess.CompletedProcess(argv, 0, f"\tstate = {state}\n", "")
        if argv[1] == "bootstrap":
            self.loaded = self.running = True
        if argv[1] == "bootout":
            self.loaded = self.running = False
        return subprocess.CompletedProcess(argv, 0, "", "")


def _control(tmp_path, runner, url="postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp"):
    plist = tmp_path / "service.plist"
    plist.write_bytes(
        plistlib.dumps(
            {"Label": "com.qiu.futures-agent-os.simulation", "EnvironmentVariables": {"FAO_DATABASE_URL": url}}
        )
    )
    return LaunchdServiceControl(plist=plist, runner=runner, uid=501)


def test_start_bootstraps_unloaded_service_and_is_noop_when_running(tmp_path):
    runner = _Launchctl(loaded=False, running=False)
    result = _control(tmp_path, runner).start()
    assert result["after"] == {
        "label": "com.qiu.futures-agent-os.simulation",
        "loaded": True,
        "running": True,
        "pid": 77,
    }
    assert ["launchctl", "bootstrap", "gui/501", str(tmp_path / "service.plist")] in runner.calls
    running = _Launchctl(loaded=True, running=True)
    _control(tmp_path, running).start()
    assert [call[1] for call in running.calls] == ["print", "print"]


def test_restart_requires_running_process_and_control_failures_are_explicit(tmp_path):
    with pytest.raises(ServiceControlError) as stopped:
        _control(tmp_path, _Launchctl(loaded=True, running=False)).restart()
    assert stopped.value.code == "SERVICE_RESTART_UNSAFE"
    with pytest.raises(ServiceControlError) as failed:
        _control(tmp_path, _Launchctl(loaded=True, running=True, fail="bootout")).stop()
    assert failed.value.code == "SERVICE_CONTROL_FAILED"


def test_database_binding_compares_host_database_and_user_not_driver_spelling(tmp_path):
    control = _control(tmp_path, _Launchctl(loaded=True, running=True))
    control.require_same_database("postgresql://qiu@/fao_grok_simulation?host=/tmp")
    with pytest.raises(ServiceControlError) as mismatch:
        control.require_same_database("postgresql+psycopg://qiu@/fao_grok007_it_20260925?host=/tmp")
    assert mismatch.value.code == "SERVICE_DATABASE_MISMATCH"
    with pytest.raises(ServiceControlError):
        control.require_same_database("postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp&port=5433")
    assert database_identity("postgresql://qiu@localhost/db") == database_identity("postgresql://qiu@localhost:5432/db")
    assert database_identity("postgresql://qiu@localhost:6543/db") != database_identity("postgresql://qiu@localhost/db")
    with pytest.raises(ServiceControlError):
        database_identity("postgresql://localhost/db")
    assert database_identity("postgresql+psycopg://qiu@localhost/db") != database_identity(
        "postgresql://qiu@/db?host=/tmp"
    )
    missing = LaunchdServiceControl(plist=tmp_path / "absent.plist", runner=_Launchctl(True, True), uid=501)
    with pytest.raises(ServiceControlError) as absent:
        missing.require_same_database("postgresql://qiu@/fao_grok_simulation?host=/tmp")
    assert absent.value.code == "SERVICE_NOT_INSTALLED"
