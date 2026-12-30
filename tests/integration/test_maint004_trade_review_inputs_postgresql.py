"""Main reads actual owner facts with exact scope and publication-time bounds."""

from datetime import timedelta
import sys
from pathlib import Path

from sqlalchemy import text
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_maint003_live_bridge_postgresql import (  # noqa: E402
    test_live_bridge_uses_later_quote_and_rolls_back_evidence_with_fill as _closed_owner_episode,
)
from test_grok_002_simulation_postgresql import db  # noqa: E402,F401
from futures_agent_os.adapters.live_pilot_simulation import LivePilotSimulation  # noqa: E402
from futures_agent_os.learning_review.live_trade_reviews import read_live_trade_reviews  # noqa: E402


@pytest.mark.parametrize("variety", ("I", "LH"))
def test_trade_reviews_scope_publication_and_owner_facts(db, monkeypatch, variety):  # noqa: F811
    _closed_owner_episode(db, monkeypatch, variety)
    with db.begin() as connection:
        latest = connection.execute(text("SELECT max(event_at) FROM fao.maint003_event_evidence")).scalar_one()
        kwargs = dict(
            account_id=str(LivePilotSimulation().account_id),
            instrument=f"DCE.{variety}2606",
            decision_scope=f"main-{variety.lower()}",
            as_of=latest + timedelta(seconds=1),
        )
        reviews = read_live_trade_reviews(connection, **kwargs)
        assert len(reviews) == 1
        item = reviews[0]
        assert item["facts"]["executions"] and item["facts"]["ledger"]
        assert item["source_decision_scope"] == "maint003-live-pilot"
        assert item["decision_scope"] == kwargs["decision_scope"]
        assert item["activation_allowed"] is False
        assert not read_live_trade_reviews(connection, **{**kwargs, "instrument": "DCE.RB2606"})
        assert not read_live_trade_reviews(
            connection, **{**kwargs, "account_id": "simulation_account_00000000-0000-7000-8000-000000000099"}
        )
        assert not read_live_trade_reviews(connection, **{**kwargs, "as_of": latest - timedelta(seconds=1)})
        connection.execute(
            text("""UPDATE fao.maint003_event_evidence
            SET payload=jsonb_set(payload,'{review_recorded_at}',to_jsonb(CAST(:future AS text)),true)
            WHERE jsonb_array_length(payload->'closed_reviews')>0"""),
            {"future": (latest + timedelta(seconds=10)).isoformat()},
        )
        assert not read_live_trade_reviews(connection, **kwargs)
        assert read_live_trade_reviews(connection, **{**kwargs, "as_of": latest + timedelta(seconds=11)})
