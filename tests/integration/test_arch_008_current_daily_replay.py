"""Explicit current frozen-source replay probe; no provider or research tools."""

import hashlib
import os
from pathlib import Path
import sys
import pytest
import sqlalchemy

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))
from prepare_arch008_current_proposal import load_current_stage  # noqa:E402


@pytest.mark.skipif(
    not os.environ.get("FAO_ARCH008_CURRENT_STAGE"), reason="explicit retained current-stage files required"
)
def test_frozen_current_context_rebuilds_when_stage_database_client_is_unavailable(monkeypatch):
    path = Path(os.environ["FAO_ARCH008_CURRENT_STAGE"])

    def unavailable(*args, **kwargs):
        raise ConnectionError("isolated staging database deliberately unavailable in this probe")

    monkeypatch.setattr(sqlalchemy, "create_engine", unavailable)
    stage, episode = load_current_stage(path, hashlib.sha256(path.read_bytes()).hexdigest())
    assert len(episode.records) == 40
    assert episode.contract.to_dict()["content_sha256"] == stage["episode"]["content_sha256"]
    assert episode.advisory_horizon == stage["advisory_horizon"]
