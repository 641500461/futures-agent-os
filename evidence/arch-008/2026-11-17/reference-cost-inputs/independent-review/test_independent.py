"""Independent economic/provenance checks, no provider or service operations."""

from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
import hashlib
import json
import pytest
from futures_agent_os.reference_market_data.proposal_reference import proposal_reference_inputs

ROOT = Path("/Users/qiu/work/futures-agent-os")
BASE = ROOT / "evidence/arch-008/2026-11-17/reference-cost-inputs"
ROWS = json.loads((BASE / "sources/records.json").read_text())


def test_source_hash_and_exact_transcription():
    expected = {"DCE.LH2701": ("5", "16", "0.10", "0.0002"), "DCE.I2701": ("0.5", "100", "0.08", "0.0001")}
    for row in ROWS:
        raw = (ROOT / row["source_ref"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == row["source_content_sha256"]
        assert row["published_at"] is None and row["source_updated_text"] == "2026-11-13 20:33:24"
        tick, mult, margin, close = expected[row["instrument"]]
        p = row["parameters"]
        assert (p["tick_size"], p["multiplier"], p["margin_long_rate"], p["margin_short_rate"]) == (
            tick,
            mult,
            margin,
            margin,
        )
        assert p["fees"]["open"]["value"] == p["fees"]["close_yesterday"]["value"] == "0.0001"
        assert p["fees"]["close_today"]["value"] == close
        assert ("lh2701" if "LH" in row["instrument"] else "i2701").encode() in raw


@pytest.mark.parametrize(
    "symbol,bid,ask,sim_rate,expected_fee,expected_margin",
    [("LH", "10000", "10005", "0.0002", "64.016", "24012"), ("I", "680", "680.5", "0.0001", "13.605", "10207.5")],
)
def test_governed_and_vendor_economics_distinct(symbol, bid, ask, sim_rate, expected_fee, expected_margin):
    r = next(deepcopy(x) for x in ROWS if symbol in x["instrument"])
    r.update(status="AVAILABLE_REFERENCE", execution_authority=False)
    params = deepcopy(r["parameters"])
    params.update(margin_long_rate="0.15", margin_short_rate="0.15")
    for f in params["fees"].values():
        f["value"] = sim_rate
    q = {
        "instrument": r["instrument"],
        "as_of": "2026-11-17T06:30:00+00:00",
        "snapshot_sha256": "a" * 64,
        "bid_price": bid,
        "ask_price": ask,
    }
    rule = {"instrument": r["instrument"], "snapshot_sha256": "a" * 64, "parameters": params}
    out = proposal_reference_inputs(r, [q], rule)
    assert not out["execution_authority"] and out["slippage"]["status"] == "UNKNOWN"
    sim = out["governed_simulation"]["one_lot_scenarios"]["LONG"]
    vendor = out["vendor_baseline"]["one_lot_scenarios"]["LONG"]
    assert D(sim["reference_margin_cny"]) == D(expected_margin)
    assert D(sim["exit_scenarios"]["close_today"]["round_trip_fees_cny"]) == D(expected_fee)
    assert D(vendor["reference_margin_cny"]) < D(sim["reference_margin_cny"])
    if symbol == "LH":
        assert D(vendor["exit_scenarios"]["close_today"]["round_trip_fees_cny"]) < D(expected_fee)
    assert out["governed_simulation"]["quote_basis"] == q
    q["snapshot_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="QUOTE_BINDING"):
        proposal_reference_inputs(r, [q], rule)
