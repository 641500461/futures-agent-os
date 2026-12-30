"""GROK-006 completed research artifacts remain idempotent and immutable."""

from __future__ import annotations

import json
import copy
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from run_grok_learning_experiment import _freeze, execute, persist  # noqa: E402
from futures_agent_os.shared_kernel import canonical_sha256  # noqa: E402
from futures_agent_os.research_experiment.mvp_r_003 import ExperimentResultPacket, ResearchFinalVerdict  # noqa: E402
from futures_agent_os.learning_review.grok_candidate_validation import registered_baseline_ref  # noqa: E402

DATABASE_URL = os.environ.get("FAO_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="requires isolated PostgreSQL via FAO_DATABASE_URL")


def test_completed_experiment_replay_and_conflicting_artifact() -> None:
    assert DATABASE_URL is not None
    payload = json.loads(
        (ROOT / "evidence/grok-006/official-shfe-experiment-2026-09-23.json").read_text(encoding="utf-8")
    )
    engine = create_engine(DATABASE_URL)
    try:
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            connection.execute(text("DELETE FROM fao.grok_learning_strategy_baseline"))
            connection.execute(text("DELETE FROM fao.grok_learning_experiment"))
        persist(payload, DATABASE_URL, None)
        repeat = {**payload, "recorded_at": "2026-09-24T00:00:00+00:00"}
        persist(repeat, DATABASE_URL, None)
        with engine.connect() as connection:
            row = connection.execute(
                text("SELECT verdict,payload FROM fao.grok_learning_experiment WHERE content_sha256=:digest"),
                {"digest": payload["content_sha256"]},
            ).one()
            assert row.verdict == "REJECT"
            assert row.payload == payload
            baseline = connection.execute(
                text("""SELECT experiment_sha256,state,activation_allowed
                    FROM fao.grok_learning_strategy_baseline WHERE strategy_ref=:ref"""),
                {"ref": registered_baseline_ref(payload)},
            ).one()
            assert baseline.experiment_sha256 == payload["content_sha256"]
            assert baseline.state == "REGISTERED_RESEARCH_ONLY"
            assert baseline.activation_allowed is False
        tampered = {**payload, "promotion_allowed": True}
        with pytest.raises(ValueError, match="digest mismatch"):
            persist(tampered, DATABASE_URL, None)
        forged = copy.deepcopy(payload)
        forged["result"]["tool_runs"][2]["metrics"].append(["max_drawdown_ratio", "0.1"])
        forged["content_sha256"] = canonical_sha256(
            _freeze({key: value for key, value in forged.items() if key not in {"content_sha256", "recorded_at"}})
        )
        with pytest.raises(ValueError, match="contract mismatch"):
            persist(forged, DATABASE_URL, None)
        duplicated = copy.deepcopy(payload)
        result = ExperimentResultPacket.hydrate(duplicated["result"])
        result = replace(result, tool_runs=(*result.tool_runs, result.tool_runs[0]))
        verdict = ResearchFinalVerdict.hydrate(duplicated["verdict"])
        duplicated["result"] = result.to_dict()
        duplicated["verdict"] = replace(verdict, result_refs=(result.identity,)).to_dict()
        duplicated["content_sha256"] = canonical_sha256(
            _freeze({key: value for key, value in duplicated.items() if key not in {"content_sha256", "recorded_at"}})
        )
        with pytest.raises(ValueError, match="exactly one request and run"):
            persist(duplicated, DATABASE_URL, None)
        with pytest.raises(ValueError, match="candidate must exist"):
            persist(payload, DATABASE_URL, "lesson_candidate_00000000-0000-0000-0000-000000000001")
        with engine.connect() as connection:
            assert connection.execute(text("SELECT count(*) FROM fao.grok_learning_experiment")).scalar_one() == 1
    finally:
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            connection.execute(text("DELETE FROM fao.grok_learning_strategy_baseline"))
            connection.execute(text("DELETE FROM fao.grok_learning_experiment"))
        engine.dispose()


def test_in_memory_experiment_persists_with_exact_tuple_result_reference() -> None:
    assert DATABASE_URL is not None
    # Rehydrate the sealed experiment when its private normalized market archive is absent.
    if (ROOT / "datasets/mvp-r-001/normalized").is_dir():
        payload = execute("r003-ag-uptrend")
    else:
        payload = _freeze(json.loads((ROOT / "evidence/grok-006/official-shfe-experiment-2026-09-23.json").read_text()))
        assert payload["research_episode_id"] == "r003-ag-uptrend"
        assert (
            canonical_sha256({k: v for k, v in payload.items() if k not in {"content_sha256", "recorded_at"}})
            == payload["content_sha256"]
        )
    walk = next(run for run in payload["result"]["tool_runs"] if run["tool"] == "walk_forward_test")
    metrics = dict(walk["metrics"])
    assert metrics["oos_daily_close_proxy_max_drawdown_ratio_unit"] == "ratio"
    assert metrics["oos_daily_close_proxy_max_drawdown_method"] == "additive_oos_daily_close_net_return.v1"
    assert 0 <= Decimal(metrics["oos_daily_close_proxy_max_drawdown_ratio"]) <= 1
    assert isinstance(payload["verdict"]["result_refs"], tuple)
    payload["recorded_at"] = datetime.now(UTC).isoformat()
    engine = create_engine(DATABASE_URL)
    try:
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            connection.execute(text("DELETE FROM fao.grok_learning_strategy_baseline"))
            connection.execute(text("DELETE FROM fao.grok_learning_experiment"))
        persist(payload, DATABASE_URL, None)
        with engine.connect() as connection:
            row = connection.execute(
                text("SELECT payload FROM fao.grok_learning_experiment WHERE content_sha256=:digest"),
                {"digest": payload["content_sha256"]},
            ).scalar_one()
            assert row["content_sha256"] == payload["content_sha256"]
            assert row["result"]["plan_ref"] == payload["result"]["plan_ref"]
    finally:
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            connection.execute(text("DELETE FROM fao.grok_learning_strategy_baseline"))
            connection.execute(text("DELETE FROM fao.grok_learning_experiment"))
        engine.dispose()
