"""Frozen actual static catalog diagnostic; no provider or market connection."""

from datetime import datetime
import json
from pathlib import Path
import pytest
from futures_agent_os.adapters.pilot_startup_registry import _static_aliases

ROOT = Path("/Users/qiu/work/futures-agent-os")
ROWS = json.loads(
    (
        ROOT / "evidence/arch-008/2026-11-16/resumed-validation/deployment/startup-current-identity/source-current.json"
    ).read_text()
)
OLD = json.loads(
    (ROOT / "evidence/arch-008/2026-11-16/resumed-validation/independent-review/rules-v1-reproduction.json").read_text()
)


def test_frozen_current_lh_matches_old_identity(tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(OLD))
    item = ROWS[0]
    aliases, evidence = _static_aliases(
        tmp_path, item["row"]["instrument_id"], item["row"], datetime.fromisoformat(item["acquired_at"])
    )
    assert len(aliases) == 2 and evidence["execution_authority"] is False


def test_frozen_current_i_reproduces_old_expiry_rejection(tmp_path):
    (tmp_path / "rules.json").write_text(json.dumps(OLD))
    item = ROWS[1]
    assert item["catalog_expiry_shanghai"].startswith("2027-01-15")
    assert item["rule_last_trading_date"] == "2027-01-14"
    with pytest.raises(ValueError, match="expiry differs"):
        _static_aliases(
            tmp_path, item["row"]["instrument_id"], item["row"], datetime.fromisoformat(item["acquired_at"])
        )
