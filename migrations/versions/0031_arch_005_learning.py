"""Closed canonical episodes and independently leased learning work."""

from alembic import op

revision = "0031_arch_005_learning"
down_revision = "0030_arch_004_plan_owner"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.arch_learning_episode (
        episode_key TEXT PRIMARY KEY, account_id UUID NOT NULL, instrument TEXT NOT NULL,
        source JSONB NOT NULL, source_sha256 TEXT NOT NULL, review JSONB NOT NULL,
        reflection JSONB NOT NULL, reviewed_at TIMESTAMPTZ NOT NULL)""")
    op.execute("""CREATE TABLE fao.arch_learning_freeze (
        episode_key TEXT PRIMARY KEY REFERENCES fao.arch_learning_episode(episode_key),
        frozen JSONB NOT NULL, frozen_sha256 TEXT NOT NULL, frozen_at TIMESTAMPTZ NOT NULL)""")
    op.execute("""CREATE TABLE fao.arch_learning_result (
        episode_key TEXT PRIMARY KEY REFERENCES fao.arch_learning_freeze(episode_key),
        result_ref TEXT NOT NULL UNIQUE, payload JSONB NOT NULL, assessment JSONB NOT NULL,
        recorded_at TIMESTAMPTZ NOT NULL)""")
    op.execute(
        "GRANT SELECT ON fao.arch_learning_episode,fao.arch_learning_freeze,fao.arch_learning_result TO fao_runtime"
    )
    op.execute("RESET ROLE")
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("""CREATE TABLE agent_shadow.learning_work (
        episode_key TEXT PRIMARY KEY, phase TEXT NOT NULL DEFAULT 'REVIEW'
            CHECK(phase IN ('REVIEW','FREEZE','EXPERIMENT','COMPLETE')),
        attempts INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0,
        lease_owner TEXT, lease_until TIMESTAMPTZ, available_at TIMESTAMPTZ NOT NULL,
        last_error TEXT, updated_at TIMESTAMPTZ NOT NULL)""")
    op.execute("GRANT SELECT,INSERT,UPDATE ON agent_shadow.learning_work TO fao_agent_worker")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("DROP TABLE agent_shadow.learning_work")
    op.execute("RESET ROLE")
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE fao.arch_learning_result,fao.arch_learning_freeze,fao.arch_learning_episode")
    op.execute("RESET ROLE")
