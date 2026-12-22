"""Real MVCC publication/idempotency; fixtures are not model or field evidence."""

from datetime import UTC, datetime, timedelta
import os
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.research_proposals import (
    ResearchProposalProjection,
    publish_proposal,
    publish_proposal_experiment,
    candidate_research_gaps,
)
from futures_agent_os.agent_orchestration.arch_shadow import SourceQuoteReader
from test_arch_008_research_proposals import prepared as proposal_fixture, prose_variant, fixture_rejected_payload  # noqa:F401
from run_arch007_learning_daemon import ExactRegisteredBackend


@pytest.fixture
def prepared(request):
    return request.getfixturevalue("proposal_fixture")


pytestmark = pytest.mark.skipif(
    "fao_arch008_shadow_" not in os.environ.get("FAO_DATABASE_URL", ""), reason="disposable ARCH008 PostgreSQL required"
)


@pytest.fixture
def db():
    engine = create_engine(os.environ["FAO_DATABASE_URL"])
    with engine.begin() as c:
        c.execute(text("DELETE FROM agent_shadow.research_proposal_experiment"))
        c.execute(text("DELETE FROM agent_shadow.research_proposal"))
    yield engine
    with engine.begin() as c:
        c.execute(text("DELETE FROM agent_shadow.research_proposal_experiment"))
        c.execute(text("DELETE FROM agent_shadow.research_proposal"))
    engine.dispose()


def test_repeatable_read_excludes_later_commit_and_new_snapshot_sees_proposal(db, prepared):
    entry = prepared[-1]
    projection = ResearchProposalProjection(account_id="test-account", strategy_ref="grok-bot-discretionary-v1")
    event = SimpleNamespace(instrument="SHFE.AG2612", decision_scope="prod-ag2612-simulation")
    # Writer publishes timestamp BEFORE reader cutoff but commits AFTER its MVCC
    # snapshot. A self-declared timestamp/file filter would leak this row.
    with db.connect() as writer:
        tx = writer.begin()
        proposal_ref = publish_proposal(writer, account_id="test-account", entry=entry)
        assert publish_proposal(writer, account_id="test-account", entry=entry) == proposal_ref
        with db.connect() as reader:
            with reader.begin():
                reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                cutoff = reader.execute(text("SELECT clock_timestamp(),pg_current_snapshot()")).one()[0]
                tx.commit()
                assert projection(reader, event, cutoff)["research_proposals"] == []
        with db.connect() as reader:
            result = projection(reader, event, datetime.now(UTC))
            assert len(result["research_proposals"]) == 1
            assert result["research_proposals"][0]["proposal_ref"] == proposal_ref
            assert result["research_proposals"][0]["prepared"] == entry["prepared"]
            assert reader.execute(text("SELECT count(*) FROM agent_shadow.research_proposal")).scalar_one() == 1
            assert projection(reader, event, datetime.now(UTC) + timedelta(hours=2))["research_proposals"] == []
            event.instrument = "SHFE.AU2612"
            assert projection(reader, event, datetime.now(UTC))["research_proposals"] == []


def test_after_decision_publication_cannot_retroactively_register_original_hypothesis(db, prepared, tmp_path):
    entry = prepared[-1]
    run = uuid4()
    registry = tmp_path / "legacy-empty.json"
    registry.write_text(json.dumps({"schema_version": "arch007-learning-bindings/1", "entries": []}))
    try:
        with db.begin() as c:
            for kind, content in (
                ("SNAPSHOT", {"research_proposals": []}),
                ("OPPORTUNITY_SCAN", {"research_binding": entry["research_binding"]}),
            ):
                c.execute(
                    text("""INSERT INTO agent_shadow.artifact(run_id,kind,content,content_sha256)
                    VALUES (:run,:kind,CAST(:content AS jsonb),:hash)"""),
                    {"run": run, "kind": kind, "content": json.dumps(content), "hash": "0" * 64},
                )
        # prepared_at is deliberately earlier than decision, publication is not.
        with db.begin() as c:
            publish_proposal(c, account_id="test-account", entry=entry)
        with pytest.raises(ValueError, match="ORIGINAL_PROPOSAL_NOT_IN_SNAPSHOT"):
            ExactRegisteredBackend(db, registry).prepare(
                {
                    "intent": {"request_key": "arch007:" + str(run)},
                    "instrument": "SHFE.AG2612",
                    "strategy_ref": "grok-bot-discretionary-v1",
                }
            )
    finally:
        with db.begin() as c:
            c.execute(text("DELETE FROM agent_shadow.artifact WHERE run_id=:run"), {"run": run})


def test_source_reader_uses_same_rr_cutoff_and_keeps_quote_and_research_semantics_distinct(db, prepared):
    entry = prepared[-1]
    with db.begin() as c:
        publish_proposal(c, account_id="test-account", entry=entry)
    projection = ResearchProposalProjection(account_id="test-account", strategy_ref="grok-bot-discretionary-v1")
    event = SimpleNamespace(
        account_id="test-account",
        instrument="SHFE.AG2612",
        decision_scope="prod-ag2612-simulation",
        trading_date="2026-11-04",
    )
    snapshot = SourceQuoteReader(db, research_projection=projection).read(event, datetime.now(UTC) - timedelta(hours=1))
    assert snapshot["research_proposals"][0]["research_binding"] == entry["research_binding"]
    assert snapshot["source_read_snapshot"]["isolation"] == "REPEATABLE_READ_READ_ONLY"
    assert snapshot["snapshot_at"] == snapshot["source_read_snapshot"]["cutoff"]
    assert snapshot["is_trade_bar"] is False
    assert snapshot["quote_flags_scope"] == "quote_records_only"
    assert snapshot["execution_authority"] is False


def test_semantically_same_plan_cannot_be_published_as_independent_wording(db, prepared):
    entry = prepared[-1]
    with db.begin() as c:
        original = publish_proposal(c, account_id="test-account", entry=entry)
        assert publish_proposal(c, account_id="test-account", entry=entry) == original
    with db.begin() as c:
        with pytest.raises(ValueError, match="SEMANTIC_DUPLICATE"):
            publish_proposal(c, account_id="test-account", entry=prose_variant(entry))
        assert c.execute(text("SELECT count(*) FROM agent_shadow.research_proposal")).scalar_one() == 1


def test_known_reject_is_append_only_visible_and_cannot_be_published_as_unrejected_draft(db, prepared):
    entry = prepared[-1]
    payload = fixture_rejected_payload(entry)
    with db.begin() as c:
        result_ref = publish_proposal_experiment(c, account_id="test-account", entry=entry, payload=payload)
        assert publish_proposal_experiment(c, account_id="test-account", entry=entry, payload=payload) == result_ref
        with pytest.raises(ValueError, match="KNOWN_REJECTED"):
            publish_proposal(c, account_id="test-account", entry=entry)
        with pytest.raises(ValueError, match="KNOWN_REJECTED"):
            publish_proposal(c, account_id="test-account", entry=prose_variant(entry))
    event = SimpleNamespace(instrument="SHFE.AG2612", decision_scope="prod-ag2612-simulation")
    with db.connect() as c:
        observed = ResearchProposalProjection(account_id="test-account", strategy_ref="grok-bot-discretionary-v1")(
            c, event, datetime.now(UTC)
        )
        assert observed["research_proposals"] == []
        assert observed["research_experiment_results"][0]["verdict"] == "REJECT"
        assert candidate_research_gaps(observed, entry["research_binding"]) == [
            "NEED_MORE_DATA:EXACT_RESEARCH_HYPOTHESIS_REJECTED"
        ]
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_result")).scalar_one() == 0
        event.instrument = "SHFE.AU2612"
        assert (
            ResearchProposalProjection(account_id="test-account", strategy_ref="grok-bot-discretionary-v1")(
                c, event, datetime.now(UTC)
            )["research_experiment_results"]
            == []
        )


@pytest.mark.parametrize("alias", [False, True])
def test_preexisting_proposal_stays_rejected_beyond_recent_history_limit(db, prepared, alias):
    entry = prepared[-1]
    published = prose_variant(entry) if alias else entry
    with db.begin() as c:
        publish_proposal(c, account_id="test-account", entry=published)
        rejected = publish_proposal_experiment(
            c, account_id="test-account", entry=entry, payload=fixture_rejected_payload(entry)
        )
        for index in range(101):
            c.execute(
                text("""INSERT INTO agent_shadow.research_proposal_experiment
              (account_id,decision_scope,strategy_ref,instrument,proposal_ref,experiment_ref,semantic_sha256,binding,payload,verdict)
              VALUES ('test-account','prod-ag2612-simulation','grok-bot-discretionary-v1','SHFE.AG2612','fixture:other',:ref,:semantic,
              CAST(:binding AS jsonb),CAST(:payload AS jsonb),'ACCEPT')"""),
                {
                    "ref": "fixture:unrelated-newer:" + str(index),
                    "semantic": "f" * 64,
                    "binding": json.dumps({"unrelated": index}),
                    "payload": json.dumps({"criterion_policy": "fixture-only", "verdict_scope": "unrelated-fixture"}),
                },
            )
    event = SimpleNamespace(instrument="SHFE.AG2612", decision_scope="prod-ag2612-simulation")
    with db.connect() as c:
        facts = ResearchProposalProjection(account_id="test-account", strategy_ref="grok-bot-discretionary-v1")(
            c, event, datetime.now(UTC)
        )
    assert rejected in [row["experiment_ref"] for row in facts["research_experiment_results"]]
    assert "REJECTED" in candidate_research_gaps(facts, published["research_binding"])[0]
