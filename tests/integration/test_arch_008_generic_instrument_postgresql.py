"""Exercise upgraded publication tables and generic lookups in a migrated disposable DB."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.adapters.tqsdk_research_bars import publish_research_bars, read_research_bars
from futures_agent_os.reference_market_data.proposal_reference import publish_reference, read_reference
from test_arch_008_research_bars import capture_nonpilot_contract

URL = os.environ.get("FAO_GENERIC_INSTRUMENT_TEST_URL", "")
pytestmark = pytest.mark.skipif("fao_arch008_instrument_test_" not in URL, reason="explicit disposable DB required")


def test_configured_nonpilot_contract_survives_real_sql(tmp_path):
    engine = create_engine(URL)
    manifest, _ = capture_nonpilot_contract(tmp_path, 300)
    contract = manifest.instrument_universe[0]
    samples = json.loads(Path("evidence/arch-008/2026-11-17/reference-cost-inputs/sources/records.json").read_text())
    reference = {**samples[0], "instrument": contract, "decision_scope": "other-configured-simulation"}
    try:
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            publish_research_bars(connection, tmp_path, manifest)
            identity = publish_reference(connection, reference)
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, connection.begin():
            connection.execute(text("SET TRANSACTION READ ONLY"))
            connection.execute(text("SET LOCAL ROLE fao_agent_worker"))
            cutoff = datetime.now(UTC)
            bars = read_research_bars(
                connection, tmp_path, instrument=contract, as_of=cutoff, duration_seconds=300, min_bars=2
            )
            assert bars["research_bar_status"] == "READY"
            assert len(bars["research_bars"]) >= 2
            assert bars["research_bar_coverage"]["instrument"] == contract
            item = read_reference(
                connection, instrument=contract, decision_scope=reference["decision_scope"], as_of=cutoff
            )
            assert item["reference_sha256"] == identity
            assert (
                read_reference(connection, instrument=contract, decision_scope="wrong-scope", as_of=cutoff)["status"]
                == "MISSING"
            )
    finally:
        engine.dispose()
