"""Independent frozen guard review using typed synthetic paired RAM reads."""

from datetime import timedelta
import importlib.util
import os
from pathlib import Path
import pytest
from test_pilot_current_q4 import build_pair
from futures_agent_os.adapters import pilot_current_q4 as port
from futures_agent_os.reference_market_data import contract_rule_content_sha256

path = Path(__file__).resolve().parents[1] / "release/source_guard.py"
spec = importlib.util.spec_from_file_location("independent_source_guard", path)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def sample(night):
    ingress, rules, now = build_pair(night)
    lh = next(contract_rule_content_sha256(r) for r in rules.rules if r.instrument.reference_id == "DCE.LH2701")
    args = dict(
        pid=os.getpid(),
        account_id="00000000-0000-7636-a58b-971d39e5c4f2",
        scope="main-lh-i-simulation",
        config_version="independent",
        process_started=now - timedelta(minutes=5),
        now=now,
        lh_rule_sha256=lh,
    )
    return port.paired_read(ingress, "independent", rules, now), args


@pytest.mark.parametrize("night", [True, False])
def test_current_pair_accepted(night):
    reply, args = sample(night)
    assert guard.validate_pair(reply, **args)["proof"]["execution_authority"] is False


@pytest.mark.parametrize(
    "change",
    [
        "pid",
        "config",
        "stale",
        "future",
        "wrong_calendar",
        "phase_end",
        "missing",
        "crossed",
        "previous_process",
        "wrong_lh_rule",
    ],
)
def test_changed_pair_rejected(change):
    reply, args = sample(change == "wrong_lh_rule")
    row = reply["sources"][0]
    if change == "pid":
        reply["pid"] += 1
    if change == "config":
        reply["config_version"] = "wrong"
    if change == "stale":
        row["event_time"] = (args["now"] - timedelta(seconds=31)).isoformat()
    if change == "future":
        row["event_time"] = (args["now"] + timedelta(seconds=1)).isoformat()
    if change == "wrong_calendar":
        row["calendar_source_ref"] = "local-simulation:weekday-assumption"
    if change == "phase_end":
        row["phase_end"] = args["now"].isoformat()
    if change == "missing":
        reply["sources"].pop()
    if change == "crossed":
        row["bid"] = "99999"
    if change == "previous_process":
        args["process_started"] = args["now"] - timedelta(milliseconds=200)
    if change == "wrong_lh_rule":
        reply["not_applicable"][0]["rule_sha256"] = "f" * 64
    with pytest.raises(ValueError):
        guard.validate_pair(reply, **args)
