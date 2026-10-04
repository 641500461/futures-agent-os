"""GROK-006 immutable episode, review, feedback, and lesson projections.

Revision ID: 0016_grok_006_learning
Revises: 0015_grok_004_work_items
"""

from alembic import op

revision = "0016_grok_006_learning"
down_revision = "0015_grok_004_work_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_learning_episode (
        episode_id UUID PRIMARY KEY,
        decision_episode_id UUID NOT NULL,
        entry_fill_id UUID NOT NULL UNIQUE REFERENCES fao.grok_simulation_fill(fill_id),
        exit_fill_ids JSONB NOT NULL,
        instrument TEXT NOT NULL,
        direction TEXT NOT NULL CHECK (direction IN ('LONG','SHORT')),
        quantity NUMERIC NOT NULL CHECK (quantity > 0),
        opened_at TIMESTAMPTZ NOT NULL,
        closed_at TIMESTAMPTZ NOT NULL CHECK (closed_at >= opened_at),
        system_facts JSONB NOT NULL,
        projection_sha256 CHAR(64) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        CHECK (jsonb_typeof(exit_fill_ids)='array' AND jsonb_array_length(exit_fill_ids)>0),
        CHECK (jsonb_typeof(system_facts)='object')
    )""")
    op.execute("""CREATE TABLE fao.grok_learning_source_fact (
        fact_id UUID PRIMARY KEY,
        episode_id UUID NOT NULL REFERENCES fao.grok_learning_episode(episode_id),
        source_kind TEXT NOT NULL CHECK (source_kind IN ('SYSTEM','BOT','USER')),
        source_context TEXT NOT NULL,
        event_type TEXT NOT NULL CHECK (event_type IN ('DECISION','EXECUTION','ACCOUNTING')),
        source_ref TEXT NOT NULL,
        source_version BIGINT NOT NULL CHECK (source_version > 0),
        occurred_at TIMESTAMPTZ NOT NULL,
        available_at TIMESTAMPTZ NOT NULL CHECK (available_at >= occurred_at),
        payload JSONB NOT NULL,
        payload_sha256 CHAR(64) NOT NULL,
        UNIQUE (episode_id,source_ref)
    )""")
    op.execute("""CREATE TABLE fao.grok_learning_trade_review (
        review_id UUID PRIMARY KEY,
        request_id TEXT NOT NULL UNIQUE REFERENCES fao.grok_operator_command(request_id),
        episode_id UUID NOT NULL UNIQUE REFERENCES fao.grok_learning_episode(episode_id),
        source_kind TEXT NOT NULL DEFAULT 'BOT' CHECK (source_kind='BOT'),
        source_ref TEXT NOT NULL,
        trade_review JSONB NOT NULL,
        reflection JSONB NOT NULL,
        content_sha256 CHAR(64) NOT NULL,
        submitted_at TIMESTAMPTZ NOT NULL,
        CHECK (jsonb_typeof(trade_review)='object'),
        CHECK (jsonb_typeof(reflection)='object')
    )""")
    op.execute("""CREATE TABLE fao.grok_learning_lesson_candidate (
        candidate_id UUID PRIMARY KEY,
        review_id UUID NOT NULL UNIQUE REFERENCES fao.grok_learning_trade_review(review_id),
        episode_id UUID NOT NULL UNIQUE REFERENCES fao.grok_learning_episode(episode_id),
        instrument TEXT NOT NULL,
        source_kind TEXT NOT NULL DEFAULT 'BOT' CHECK (source_kind='BOT'),
        candidate JSONB NOT NULL,
        content_sha256 CHAR(64) NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'CANDIDATE' CHECK (status='CANDIDATE'),
        activation_allowed BOOLEAN NOT NULL DEFAULT FALSE CHECK (NOT activation_allowed),
        created_at TIMESTAMPTZ NOT NULL,
        CHECK (jsonb_typeof(candidate)='object')
    )""")
    op.execute("""CREATE TABLE fao.grok_learning_feedback (
        feedback_id UUID PRIMARY KEY,
        request_id TEXT NOT NULL UNIQUE REFERENCES fao.grok_operator_command(request_id),
        episode_id UUID REFERENCES fao.grok_learning_episode(episode_id),
        source_kind TEXT NOT NULL DEFAULT 'USER' CHECK (source_kind='USER'),
        source_ref TEXT NOT NULL,
        feedback JSONB NOT NULL,
        content_sha256 CHAR(64) NOT NULL,
        submitted_at TIMESTAMPTZ NOT NULL,
        CHECK (jsonb_typeof(feedback)='object')
    )""")
    op.execute("CREATE INDEX grok_learning_episode_closed ON fao.grok_learning_episode (closed_at,episode_id)")
    op.execute("CREATE INDEX grok_learning_fact_episode ON fao.grok_learning_source_fact (episode_id,event_type)")
    op.execute("CREATE INDEX grok_learning_feedback_episode ON fao.grok_learning_feedback (episode_id,submitted_at)")
    op.execute("""UPDATE fao.grok_operator_work SET status='EXPIRED',lease_until=NULL,updated_at=CURRENT_TIMESTAMP
        WHERE kind='TRADE_REVIEW' AND status IN ('PENDING','CLAIMED') AND NOT (payload ? 'episode_id')""")
    op.execute("""GRANT SELECT ON fao.grok_learning_episode, fao.grok_learning_source_fact,
        fao.grok_learning_trade_review, fao.grok_learning_lesson_candidate,
        fao.grok_learning_feedback TO fao_runtime""")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    for table in (
        "feedback",
        "lesson_candidate",
        "trade_review",
        "source_fact",
        "episode",
    ):
        op.execute(f"DROP TABLE IF EXISTS fao.grok_learning_{table}")
    op.execute("RESET ROLE")
