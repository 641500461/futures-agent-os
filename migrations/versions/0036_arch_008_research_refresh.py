"""Bounded research jobs, separate from market facts and trading workflows."""

from alembic import op

revision = "0036_arch_008_research_refresh"
down_revision = "0035_arch_008_research_proposals"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("""CREATE TABLE agent_checkpoint.research_refresh_job (
        job_key TEXT PRIMARY KEY, scope JSONB NOT NULL, state TEXT NOT NULL,
        source_attempts INTEGER NOT NULL DEFAULT 0 CHECK(source_attempts BETWEEN 0 AND 2),
        next_attempt_at TIMESTAMPTZ, lease_owner TEXT, lease_until TIMESTAMPTZ,
        fencing_token BIGINT NOT NULL DEFAULT 0, model_reserved_at TIMESTAMPTZ,
        input_sha256 TEXT, checkpoint JSONB NOT NULL DEFAULT '{}'::jsonb,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        CHECK(state IN ('PENDING_SOURCE','SOURCE_READY','MODEL_RESERVED','MODEL_COMPLETE',
        'VALIDATED','PUBLISHED','DECLINE','UNKNOWN','NEED_MORE_DATA','EXPIRED')),
        CHECK(input_sha256 IS NULL OR input_sha256 ~ '^[0-9a-f]{64}$'))""")
    op.execute("GRANT SELECT,INSERT,UPDATE ON agent_checkpoint.research_refresh_job TO fao_agent_worker")
    op.execute("RESET ROLE")


def downgrade():
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("DROP TABLE agent_checkpoint.research_refresh_job")
    op.execute("RESET ROLE")
