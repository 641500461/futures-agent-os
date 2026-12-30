from copy import deepcopy
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import pytest

BASE = Path(__file__).resolve().parents[1] / "release-closed"
spec = importlib.util.spec_from_file_location("independent_closed_session", BASE / "session.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
att = json.loads((BASE / "dated-session-match.json").read_text())


@pytest.mark.parametrize(
    "clock", ["2026-11-17T15:00:00+08:00", "2026-11-17T16:00:00+08:00", "2026-11-17T20:54:59+08:00"]
)
def test_valid_only_control_metadata(clock):
    p = guard.closed_session_proof(att, datetime.fromisoformat(clock))
    assert p["execution_readiness"] == "NOT_CERTIFIED" and not p["certified_instruments"]
    assert p["last_day_phase_ended"].isoformat() == "2026-11-17T07:00:00+00:00"
    assert p["night_auction_boundary"].isoformat() == "2026-11-17T20:55:00+08:00"


@pytest.mark.parametrize(
    "clock",
    [
        "2026-11-17T14:59:59+08:00",
        "2026-11-17T20:55:00+08:00",
        "2026-11-17T21:00:00+08:00",
        "2026-11-16T16:00:00+08:00",
        "2026-11-18T16:00:00+08:00",
    ],
)
def test_outside_interval_rejects(clock):
    with pytest.raises(ValueError):
        guard.closed_session_proof(att, datetime.fromisoformat(clock))


@pytest.mark.parametrize(
    "change", ["missing", "wrongref", "futureacq", "wrongkind", "ready", "wrongcontract", "wrongday"]
)
def test_bad_metadata_rejected(change):
    x = deepcopy(att)
    if change == "missing":
        x["product_calendar_commitments"].pop()
    if change == "wrongref":
        x["product_calendar_commitments"][0]["product_source_ref"] = "old-Nov16-certificate"
    if change == "futureacq":
        x["provider_calendar_acquired_at"] = "2026-11-18T00:00:00+08:00"
    if change == "wrongkind":
        x["kind"] = "Q4_EXECUTION"
    if change == "ready":
        x["execution_readiness"] = "CERTIFIED"
    if change == "wrongcontract":
        x["product_calendar_commitments"][0]["source_periods"]["actual_contract"] = "DCE.i2705"
    if change == "wrongday":
        x["product_calendar_commitments"][0]["source_periods"]["trading_date"] = "2026-11-16"
    with pytest.raises(ValueError):
        guard.closed_session_proof(x, datetime.fromisoformat("2026-11-17T16:00:00+08:00"))
