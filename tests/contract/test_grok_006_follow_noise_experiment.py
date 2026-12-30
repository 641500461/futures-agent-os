"""The FOLLOW-in-NOISE wrapper preserves its published parent and complete suite."""

from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from futures_agent_os.research_experiment.mvp_r_003 import HypothesisSpec

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import run_grok_follow_noise_experiment as wrapper  # noqa: E402


def test_follow_parent_must_match_existing_published_hypothesis() -> None:
    artifact = json.loads(wrapper.PARENT_EVIDENCE.read_text(encoding="utf-8"))
    parent = HypothesisSpec.hydrate(artifact["hypothesis"])
    assert wrapper.published_parent_digest(parent) == artifact["content_sha256"]
    with pytest.raises(ValueError, match="differs from its published"):
        wrapper.published_parent_digest(replace(parent, hypothesis_id="different-parent"))


def test_incomplete_or_failed_tool_suite_cannot_be_published() -> None:
    successful = tuple(SimpleNamespace(tool=name, status="SUCCESS") for name in wrapper._TOOLS)
    wrapper.require_complete_result(SimpleNamespace(complete=True, tool_runs=successful))
    with pytest.raises(ValueError, match="did not complete"):
        wrapper.require_complete_result(SimpleNamespace(complete=False, tool_runs=successful))
    failed = (*successful[:-1], SimpleNamespace(tool=wrapper._TOOLS[-1], status="FAILED"))
    with pytest.raises(ValueError, match="did not complete"):
        wrapper.require_complete_result(SimpleNamespace(complete=False, tool_runs=failed))
    with pytest.raises(ValueError, match="did not complete"):
        wrapper.require_complete_result(SimpleNamespace(complete=True, tool_runs=successful[:-1]))
