"""Real isolated PostgreSQL PITR with an initially live authority chain."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil

import pytest


SCRIPT = Path(__file__).parents[2] / "scripts" / "run_local_004_nonempty_pitr_drill.py"
spec = importlib.util.spec_from_file_location("run_local_004_nonempty_pitr_drill", SCRIPT)
assert spec is not None and spec.loader is not None
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)


@pytest.mark.skipif(
    any(shutil.which(binary) is None for binary in ("initdb", "pg_ctl", "pg_basebackup", "psql", "createdb")),
    reason="requires PostgreSQL server binaries",
)
def test_pitr_quarantines_live_receipt_and_reservation() -> None:
    result = drill.run_drill()
    assert result["status"] == "PASS"
    assert result["recovered_mode"] == "PROTECT_ONLY"
    assert result["authority_reconciliation"] == {
        "BEFORE_QUARANTINE": "ACTIVE_HELD_ISSUED",
        "AFTER_QUARANTINE": "STALE_RELEASED_STALE",
        "DUPLICATE_SUBMIT": "REJECTED",
    }
    assert result["active_receipts_after_restore"] == 0
    assert result["active_reservations_after_restore"] == 0
