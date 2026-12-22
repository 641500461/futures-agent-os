"""File-only source policy checks; these tests grant no trading authority."""

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import runpy

import pytest

from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError
from futures_agent_os.adapters.tqsdk_ram_stream import research_grant_for
from futures_agent_os.adapters.tqsdk_readiness import load_tq_source_use_grants

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
prepare = runpy.run_path(str(HERE / "prepare_grants.py"))["prepare"]


@pytest.fixture
def candidate(tmp_path):
    baseline_path = ROOT / ".runtime/maint003/grant.json"
    baseline = json.loads(baseline_path.read_text())
    value = prepare(baseline_path, tmp_path, "2026-12-09T07:00:00+00:00")
    return baseline, value, tmp_path


def test_preserves_pair_all_fields_and_adds_exact_nonoverlapping_varieties(candidate):
    baseline, value, _ = candidate
    assert value["grants"][:1] == baseline["grants"]
    assert len(value["grants"]) == 9
    scopes = [v for g in value["grants"] for v in g["varieties"]]
    assert len(scopes) == len(set(scopes)) == 10
    assert set(scopes) == {
        "DCE.LH",
        "DCE.I",
        "SHFE.AU",
        "SHFE.CU",
        "SHFE.FU",
        "DCE.PP",
        "DCE.M",
        "DCE.Y",
        "DCE.C",
        "CZCE.CF",
    }


def test_grants_load_and_bind_local_evidence_without_export_or_new_order_authority(candidate):
    _, value, directory = candidate
    grants = load_tq_source_use_grants(directory / "merged-grant-candidate.json")
    assert len(grants) == 9
    evidence = (directory / "source-use-review.json").read_bytes()
    for grant in value["grants"][1:]:
        assert grant["evidence_sha256"] == hashlib.sha256(evidence).hexdigest()
        assert set(grant["allowed_uses"]) == {
            "RESEARCH",
            "SIMULATION_DECISION",
            "SIMULATION_EXECUTION",
            "LOCAL_RAW_RETENTION",
        }
        assert not grant["redistribution_allowed"] and grant["environment"] == "LOCAL_ONLY"
    assert json.loads(evidence)["new_open_authority_cutoff"] == "2026-12-11T00:00:00+08:00"


@pytest.mark.parametrize(
    "symbol",
    ["SHFE.au2702", "SHFE.cu2701", "SHFE.fu2701", "DCE.pp2701", "DCE.m2701", "DCE.y2705", "DCE.c2701", "CZCE.CF701"],
)
def test_source_survives_open_cutoff_for_protection_but_not_source_expiry(candidate, symbol):
    _, value, directory = candidate
    grants = load_tq_source_use_grants(directory / "merged-grant-candidate.json")
    opened = datetime.fromisoformat("2026-12-11T00:00:00+08:00")
    until = datetime.fromisoformat(value["grants"][0]["effective_until"])
    research_grant_for(symbol, grants, opened, retain_source_evidence=True)
    research_grant_for(symbol, grants, until - timedelta(microseconds=1), retain_source_evidence=True)
    with pytest.raises(TqQuoteError, match="not effective"):
        research_grant_for(symbol, grants, until, retain_source_evidence=True)
