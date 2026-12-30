"""Real isolated 0036→0038 controller migration leaves business facts unchanged."""

import importlib.util
import json
from pathlib import Path
from sqlalchemy import create_engine, text
import pytest

HERE = Path(__file__).resolve().parent
URL = "postgresql+psycopg://qiu@/fao_arch004_shadow_instrument_migration_20261118?host=/tmp"
ROOT = HERE.parents[4] / ".runtime/arch008-instrument-config-candidate"


def test_controller_migrates_explicit_isolated_ag_baseline_and_refuses_replay(tmp_path):
    engine = create_engine(URL, hide_parameters=True)
    with engine.begin() as c:
        assert (
            c.execute(text("SELECT current_database()")).scalar_one()
            == "fao_arch004_shadow_instrument_migration_20261118"
        )
        assert (
            c.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0036_arch_008_research_refresh"
        )
        c.execute(
            text(
                "INSERT INTO fao.grok_operator_control(singleton,paused,request_id,updated_at) VALUES(TRUE,TRUE,'synthetic-migration-only',now()) ON CONFLICT(singleton) DO NOTHING"
            )
        )
    spec = importlib.util.spec_from_file_location("instrument_migration_controller", HERE / "controller.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in ("src", "migrations", "alembic.ini"):
        (repo / name).symlink_to(ROOT / name)
    (repo / ".venv").symlink_to(HERE.parents[4] / ".venv")
    ctl = object.__new__(mod.Controller)
    ctl.root = repo
    ctl.out = tmp_path
    ctl.isolated = True
    ctl.m = {
        "migration_revision": "0038_arch008_instrument_scope",
        "migration_targets": [{"db_url": URL, "allowed_from": ["0036_arch_008_research_refresh"]}],
    }
    ctl.migrate()
    result = json.loads(next(tmp_path.glob("migration-*.json")).read_text())
    assert result["before"]["schema"] == "0036_arch_008_research_refresh"
    assert result["after"]["schema"] == "0038_arch008_instrument_scope"
    assert result["before"]["economics"] == result["after"]["economics"]
    assert result["before"]["control"] == result["after"]["control"]
    with pytest.raises(mod.Gate, match="SCHEMA_BASELINE_CHANGED"):
        ctl.migrate()
