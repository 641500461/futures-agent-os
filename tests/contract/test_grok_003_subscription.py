"""A main roll never drops a live actual-contract subscription."""

from __future__ import annotations

from pathlib import Path
import runpy


SERVICE = Path(__file__).resolve().parents[2] / "scripts" / "run_grok_simulation_service.py"


def test_actual_lot_remains_subscribed_when_main_symbol_changes():
    symbols = runpy.run_path(str(SERVICE), run_name="grok-service-test")["subscribed_symbols"]
    assert symbols(
        ("KQ.m@SHFE.ag", "KQ.m@SHFE.au"),
        ("SHFE.AG2610",),
    ) == ("KQ.m@SHFE.ag", "KQ.m@SHFE.au", "SHFE.ag2610")
    assert symbols(("KQ.m@SHFE.ag",), ("SHFE.AG2610", "SHFE.AG2610")) == ("KQ.m@SHFE.ag", "SHFE.ag2610")
