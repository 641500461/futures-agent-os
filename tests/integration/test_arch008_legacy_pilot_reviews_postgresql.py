"""Legacy recovery preserves provenance, cutoff and committed owner facts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys

import pytest
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_grok_002_simulation_postgresql import db  # noqa: E402,F401
from test_maint003_live_bridge_postgresql import (
    test_live_bridge_uses_later_quote_and_rolls_back_evidence_with_fill as closed_episode,
)
from futures_agent_os.adapters.live_pilot_simulation import LivePilotSimulation  # noqa: E402
from futures_agent_os.adapters.main_market_evidence import MainMarketEvidence  # noqa: E402
from futures_agent_os.learning_review.legacy_pilot_reviews import LegacyPilotReviewPublisher  # noqa: E402
from futures_agent_os.learning_review.live_trade_reviews import read_live_trade_reviews  # noqa: E402


def publisher(variety="I"):
    return LegacyPilotReviewPublisher(
        account_id=str(LivePilotSimulation().account_id),
        instruments=(f"DCE.{variety}2606",),
        decision_scope="main-lh-i-simulation",
    )


def missing_review(db, monkeypatch, variety="I"):  # noqa: F811
    closed_episode(db, monkeypatch, variety)
    with db.begin() as c:
        MainMarketEvidence.initialize(c)
        c.execute(text("DELETE FROM fao.maint004_market_evidence"))
        # Model the actual takeover: original entry stays legacy; protection
        # source is retained by Main, and its old synchronous review hook is absent.
        c.execute(
            text("""INSERT INTO fao.maint004_market_evidence
            SELECT event_id,actual_contract,event_at,jsonb_build_object('changes',jsonb_build_object('fills',payload->'fills'),'snapshot',payload->'snapshot')
            FROM fao.maint003_event_evidence WHERE jsonb_array_length(payload->'closed_reviews')>0""")
        )
        c.execute(text("DELETE FROM fao.maint003_event_evidence WHERE jsonb_array_length(payload->'closed_reviews')>0"))


@pytest.mark.parametrize("variety", ("LH", "I"))
def test_recovers_missing_review_with_real_publication_and_idempotency(db, monkeypatch, variety):  # noqa: F811
    missing_review(db, monkeypatch, variety)
    pub = publisher(variety)
    with db.begin() as c:
        before = c.execute(text("SELECT sum(amount) FROM fao.grok_simulation_ledger")).scalar_one()
        cutoff = datetime.now(UTC)
        result = pub.publish(c, as_of=cutoff)
        assert len(result["published"]) == 1 and not result["deferred"], result
        assert not pub.publish(c, as_of=cutoff)["published"]
        kwargs = dict(
            account_id=str(pub.account_id), instrument=f"DCE.{variety}2606", decision_scope=pub.decision_scope
        )
        assert not read_live_trade_reviews(c, **kwargs, as_of=cutoff)
        reviews = read_live_trade_reviews(c, **kwargs, as_of=datetime.now(UTC) + timedelta(seconds=1))
        assert len(reviews) == 1 and reviews[0]["experimental_strategy"] is True
        assert reviews[0]["source_decision_scope"] == "maint003-live-pilot"
        assert reviews[0]["facts"]["executions"] and reviews[0]["facts"]["ledger"]
        assert c.execute(text("SELECT sum(amount) FROM fao.grok_simulation_ledger")).scalar_one() == before
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_episode")).scalar_one() == 0
        assert not read_live_trade_reviews(
            c, **{**kwargs, "account_id": "00000000-0000-7000-8000-000000000099"}, as_of=datetime.now(UTC)
        )
        assert not read_live_trade_reviews(c, **{**kwargs, "instrument": "DCE.I2701"}, as_of=datetime.now(UTC))


@pytest.mark.parametrize("change", ("claim", "partial", "missing_source", "missing_fee", "pnl", "working", "scope"))
def test_invalid_or_incomplete_legacy_owner_facts_defer(db, monkeypatch, change):  # noqa: F811
    missing_review(db, monkeypatch)
    with db.begin() as c:
        if change == "claim":
            c.execute(
                text(
                    "UPDATE fao.grok_simulation_order SET producer_claim='{\"decision_scope\":\"foreign-main\"}' WHERE source_ref='local-simulation:grok-002'"
                )
            )
        elif change == "partial":
            c.execute(
                text(
                    "UPDATE fao.grok_simulation_fill SET quantity=quantity/2 WHERE source_ref='local-simulation:protection'"
                )
            )
        elif change == "missing_source":
            c.execute(text("DELETE FROM fao.maint004_market_evidence"))
        elif change == "missing_fee":
            c.execute(text("DELETE FROM fao.grok_simulation_ledger WHERE entry_type='FEE'"))
        elif change == "pnl":
            c.execute(text("UPDATE fao.grok_simulation_ledger SET amount=amount+1 WHERE entry_type='REALIZED_PNL'"))
        elif change == "working":
            c.execute(
                text(
                    "UPDATE fao.grok_simulation_order SET status='WORKING' WHERE source_ref='local-simulation:grok-002'"
                )
            )
        else:
            c.execute(
                text(
                    "UPDATE fao.grok_simulation_order SET instrument='DCE.LH2606' WHERE source_ref='local-simulation:grok-002'"
                )
            )
        result = publisher().publish(c, as_of=datetime.now(UTC))
        assert not result["published"] and result["deferred"]


def test_existing_legacy_reviews_are_not_republished(db, monkeypatch):  # noqa: F811
    closed_episode(db, monkeypatch, "I")
    with db.begin() as c:
        assert publisher().publish(c, as_of=datetime.now(UTC)) == {"published": [], "deferred": []}


def test_concurrent_recovery_commits_exactly_one_review(db, monkeypatch):  # noqa: F811
    missing_review(db, monkeypatch)

    def publish():
        with db.begin() as c:
            return publisher().publish(c, as_of=datetime.now(UTC))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: publish(), range(2)))
    assert sum(len(result["published"]) for result in results) == 1


def test_exact_pilot_account_and_configured_contract_syntax_required():
    with pytest.raises(ValueError):
        LegacyPilotReviewPublisher(
            account_id="00000000-0000-7000-8000-000000000099",
            instruments=("DCE.I2701",),
            decision_scope="main-lh-i-simulation",
        )
    with pytest.raises(ValueError):
        LegacyPilotReviewPublisher(
            account_id=str(LivePilotSimulation().account_id),
            instruments=("KQ.m@SHFE.ag",),
            decision_scope="main-lh-i-simulation",
        )


def test_cutoff_and_transaction_rollback_preserve_missing_work(db, monkeypatch):  # noqa: F811
    missing_review(db, monkeypatch)
    pub = publisher()
    with db.begin() as c:
        closed_at = c.execute(text("SELECT max(filled_at) FROM fao.grok_simulation_fill")).scalar_one()
        assert not pub.publish(c, as_of=closed_at - timedelta(microseconds=1))["published"]
    with db.connect() as c:
        tx = c.begin()
        assert len(pub.publish(c, as_of=datetime.now(UTC))["published"]) == 1
        tx.rollback()
    with db.begin() as c:
        assert len(pub.publish(c, as_of=datetime.now(UTC))["published"]) == 1
