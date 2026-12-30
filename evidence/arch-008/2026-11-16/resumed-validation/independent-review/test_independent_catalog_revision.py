"""Independent frozen actual-catalog / candidate governed rule probes, entirely offline."""

from datetime import datetime, timedelta
import importlib.util
import json
from pathlib import Path
import shutil
import pytest
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.shared_kernel import RecordedAt

ROOT = Path("/Users/qiu/work/futures-agent-os")
HERE = ROOT / "evidence/arch-008/2026-11-16/resumed-validation/deployment/startup-current-identity"
spec = importlib.util.spec_from_file_location(
    "futures_agent_os.adapters.independent_pilot_catalog_revision", HERE / "candidate/pilot_startup_registry.py"
)
candidate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(candidate)
ROWS = {x["row"]["instrument_id"]: x["row"] for x in json.loads((HERE / "source-current.json").read_text())}
RULES = json.loads((HERE / "candidate/rules.json").read_text())
ACQUIRED = datetime.fromisoformat(RULES["rules"][1]["provenance"]["acquired_at"])
NOW = ACQUIRED + timedelta(minutes=1)


@pytest.fixture
def runtime(tmp_path):
    shutil.copy2(HERE / "candidate/rules.json", tmp_path / "rules.json")
    return tmp_path


def test_real_catalog_to_versioned_rule_resolution_without_quote(runtime):
    registry, sources = candidate.pilot_startup_registry(
        runtime, read_identity=lambda symbol: ROWS[symbol], clock=lambda: NOW
    )
    actual = load_tq_contract_rule_registry(
        runtime / "rules.json", instrument_registry=registry, as_of=RecordedAt.from_datetime(NOW)
    )
    assert actual.release_version == 2
    iron = next(r for r in actual.rules if r.instrument.reference_id == "DCE.I2701")
    assert iron.version == 2 and iron.last_trading_date.value.isoformat() == "2027-01-15"
    assert iron.effective.effective_until.value.isoformat() == "2026-12-11"
    for s in sources:
        assert (
            s["execution_quote"] is False and s["execution_authority"] is False and s["daily_limits_restored"] is False
        )
        assert "last_price" not in s and "bid_price" not in s


def test_actual_future_rule_visibility_still_refuses(runtime):
    with pytest.raises(ValueError, match="not yet visible"):
        candidate._static_aliases(runtime, "DCE.i2701", ROWS["DCE.i2701"], ACQUIRED - timedelta(microseconds=1))


def test_new_pin_does_not_allow_wrong_date_or_economic_revision(runtime):
    content = json.loads((runtime / "rules.json").read_text())
    content["rules"][1]["last_trading_date"] = "2027-01-16"
    (runtime / "rules.json").write_text(json.dumps(content))
    with pytest.raises(ValueError, match="pinned rule release differs"):
        candidate._static_aliases(runtime, "DCE.i2701", ROWS["DCE.i2701"], NOW)


def test_wrong_actual_catalog_expiry_still_fails_strictly(runtime):
    row = dict(ROWS["DCE.i2701"])
    row["expire_datetime"] += 86400
    with pytest.raises(ValueError, match="expiry differs"):
        candidate._static_aliases(runtime, "DCE.i2701", row, NOW)
