"""Opt-in retained real-stage adapter parity, without model/tools or database."""

import ast
import hashlib
import os
from pathlib import Path
import sys

import pytest

from futures_agent_os.adapters import arch008_current_context as port
from futures_agent_os.learning_review.arch_learning import normalized


def test_public_current_context_has_no_cli_imports():
    tree = ast.parse(Path(port.__file__).read_text())
    imports = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not any(value.startswith(("scripts", "prepare_arch", "run_grok")) for value in imports)


@pytest.mark.skipif(not os.environ.get("FAO_ARCH008_CURRENT_STAGE"), reason="explicit retained source stage required")
def test_public_current_loader_matches_original_retained_stage_without_database(monkeypatch):
    import sqlalchemy

    sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))
    from prepare_arch008_current_proposal import load_current_stage as original
    import run_grok_learning_experiment as governed

    def unavailable(*args, **kwargs):
        raise AssertionError("No database access permitted for frozen replay")

    monkeypatch.setattr(sqlalchemy, "create_engine", unavailable)
    path = Path(os.environ["FAO_ARCH008_CURRENT_STAGE"])
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    data_key = governed.frozen._key(governed.frozen._master_secret(), "arch008-current-tq-daily-data")
    expected_stage, expected_episode = original(path, sha)
    stage, episode = port.load_current_stage(path, sha, data_authority_key=data_key)
    assert stage == expected_stage
    assert episode.records == expected_episode.records
    assert normalized(episode.contract.to_dict()) == normalized(expected_episode.contract.to_dict())
    assert normalized(episode.data_authorization) == normalized(expected_episode.data_authorization)
    assert len(episode.records) == 40
    with pytest.raises(ValueError):
        port.load_current_stage(path, sha, data_authority_key=b"x" * 32)
