"""Canonical Main closes publish review before any registered experiment."""

from datetime import UTC, datetime, timedelta
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_arch_005_learning_postgresql import learning, close_trade, canonical_setup, simulation_db  # noqa: E402,F401
from futures_agent_os.learning_review.canonical_trade_reviews import CanonicalReviewPublisher  # noqa: E402
from futures_agent_os.learning_review.live_trade_reviews import read_live_trade_reviews  # noqa: E402


def test_canonical_close_review_and_next_main_context(learning):  # noqa: F811
    db, _, intent, _, _, _, backend, clock = learning
    close_trade(learning)
    with db.begin() as c:
        # Earlier canonical fixture predates producer fencing; explicitly model
        # the current Main order's persisted scope for this publication test.
        c.execute(
            text("""UPDATE fao.grok_simulation_order SET producer_claim='{"decision_scope":"daily-main"}'
            WHERE source_ref<>'local-simulation:protection'""")
        )
    publisher = CanonicalReviewPublisher(
        account_id=str(intent.plan.account_id),
        instruments=(intent.plan.instrument,),
        strategy_ref=intent.plan.strategy_ref,
        decision_scope="daily-main",
    )
    with db.begin() as c:
        result = publisher.publish(c, as_of=clock[0])
        assert len(result["published"]) == 1 and not result["deferred"]
        source = c.execute(text("SELECT source FROM fao.arch_learning_episode")).scalar_one()
        assert source["decision_scope"] == "daily-main"
        assert c.execute(text("SELECT phase FROM agent_shadow.learning_work")).scalar_one() == "FREEZE"
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_result")).scalar_one() == 0
    assert backend.runs == 0
    cutoff = max(datetime.now(UTC), clock[0]) + timedelta(seconds=1)
    with db.begin() as c:
        assert not publisher.publish(c, as_of=cutoff)["published"]
        reviews = read_live_trade_reviews(
            c,
            account_id=str(intent.plan.account_id),
            instrument=intent.plan.instrument,
            decision_scope="daily-main",
            as_of=cutoff,
        )
        assert len(reviews) == 1
        assert reviews[0]["experimental_strategy"] is False
        assert "source" in reviews[0]["facts"] and "reflection" in reviews[0]["facts"]
        assert not read_live_trade_reviews(
            c,
            account_id=str(intent.plan.account_id),
            instrument=intent.plan.instrument,
            decision_scope="different-main",
            as_of=cutoff,
        )
        assert not read_live_trade_reviews(
            c,
            account_id=str(intent.plan.account_id),
            instrument=intent.plan.instrument,
            decision_scope="daily-main",
            as_of=c.execute(text("SELECT reviewed_at FROM fao.arch_learning_episode")).scalar_one()
            - timedelta(microseconds=1),
        )


def test_open_remainder_does_not_publish_closed_review(learning):  # noqa: F811
    db, _, intent, _, _, _, _, clock = learning
    close_trade(learning, partial=True)
    with db.begin() as c:
        c.execute(
            text("""UPDATE fao.grok_simulation_order SET producer_claim='{"decision_scope":"daily-main"}'
            WHERE source_ref<>'local-simulation:protection'""")
        )
    publisher = CanonicalReviewPublisher(
        account_id=str(intent.plan.account_id),
        instruments=(intent.plan.instrument,),
        strategy_ref=intent.plan.strategy_ref,
        decision_scope="daily-main",
    )
    with db.begin() as c:
        result = publisher.publish(c, as_of=clock[0])
        assert not result["published"] and result["deferred"]
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_episode")).scalar_one() == 0
        assert not publisher.publish(c, as_of=clock[0])["deferred"]


def test_original_canonical_scope_is_not_relabelled(learning):  # noqa: F811
    db, _, intent, _, _, _, _, clock = learning
    close_trade(learning)
    publisher = CanonicalReviewPublisher(
        account_id=str(intent.plan.account_id),
        instruments=(intent.plan.instrument,),
        strategy_ref=intent.plan.strategy_ref,
        decision_scope="new-main",
    )
    with db.begin() as c:
        assert not publisher.publish(c, as_of=clock[0])["published"]
        c.execute(
            text("""UPDATE fao.grok_simulation_order
            SET producer_claim='{"decision_scope":"earlier-main"}'
            WHERE source_ref<>'local-simulation:protection'""")
        )
        assert not publisher.publish(c, as_of=clock[0])["published"]
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_episode")).scalar_one() == 0
