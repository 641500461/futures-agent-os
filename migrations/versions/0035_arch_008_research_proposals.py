"""Append-only native research proposals, separate from canonical market facts."""

from alembic import op

revision = "0035_arch_008_research_proposals"
down_revision = "0034_arch_008_research_bars"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("""CREATE TABLE agent_shadow.research_proposal (
        account_id TEXT NOT NULL, decision_scope TEXT NOT NULL, strategy_ref TEXT NOT NULL,
        instrument TEXT NOT NULL, proposal_ref TEXT NOT NULL, content_sha256 TEXT NOT NULL,
        semantic_sha256 TEXT NOT NULL CHECK(semantic_sha256 ~ '^[0-9a-f]{64}$'),
        content JSONB NOT NULL, prepared_at TIMESTAMPTZ NOT NULL,
        published_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(), expires_at TIMESTAMPTZ NOT NULL,
        PRIMARY KEY(account_id,proposal_ref), CHECK(prepared_at<=published_at),
        UNIQUE(account_id,decision_scope,strategy_ref,semantic_sha256),
        CHECK(expires_at>prepared_at), CHECK(content_sha256 ~ '^[0-9a-f]{64}$'))""")
    op.execute("GRANT SELECT,INSERT ON agent_shadow.research_proposal TO fao_agent_worker")
    op.execute("""CREATE TABLE agent_shadow.research_proposal_experiment (
        account_id TEXT NOT NULL, decision_scope TEXT NOT NULL, strategy_ref TEXT NOT NULL,
        instrument TEXT NOT NULL, proposal_ref TEXT NOT NULL, experiment_ref TEXT NOT NULL,
        semantic_sha256 TEXT NOT NULL, binding JSONB NOT NULL, payload JSONB NOT NULL,
        verdict TEXT NOT NULL CHECK(verdict IN ('ACCEPT','REJECT','MODIFY','NEED_MORE_DATA')),
        recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(account_id,experiment_ref))""")
    op.execute("GRANT SELECT,INSERT ON agent_shadow.research_proposal_experiment TO fao_agent_worker")
    op.execute("RESET ROLE")


def downgrade():
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("DROP TABLE agent_shadow.research_proposal_experiment")
    op.execute("DROP TABLE agent_shadow.research_proposal")
    op.execute("RESET ROLE")
