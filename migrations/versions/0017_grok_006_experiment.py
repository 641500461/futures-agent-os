"""GROK-006 immutable research experiment result links.

Revision ID: 0017_grok_006_experiment
Revises: 0016_grok_006_learning
"""

from alembic import op

revision = "0017_grok_006_experiment"
down_revision = "0016_grok_006_learning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_learning_experiment (
        content_sha256 CHAR(64) PRIMARY KEY,
        research_episode_id TEXT NOT NULL,
        candidate_id UUID REFERENCES fao.grok_learning_lesson_candidate(candidate_id),
        instrument TEXT NOT NULL,
        dataset_manifest_sha256 CHAR(64) NOT NULL,
        source_code_ref TEXT NOT NULL,
        verdict TEXT NOT NULL CHECK (verdict IN ('ACCEPT','REJECT','DEFER','CONTINUE_TEST')),
        payload JSONB NOT NULL,
        recorded_at TIMESTAMPTZ NOT NULL,
        CHECK (length(content_sha256)=64),
        CHECK (length(dataset_manifest_sha256)=64)
    )""")
    op.execute("""CREATE INDEX grok_learning_experiment_candidate
        ON fao.grok_learning_experiment (candidate_id, recorded_at)""")
    op.execute("GRANT SELECT ON fao.grok_learning_experiment TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE IF EXISTS fao.grok_learning_experiment")
    op.execute("RESET ROLE")
