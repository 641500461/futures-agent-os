"""Committed local research-bar publication; separate from execution and checkpoints."""

from alembic import op

revision = "0034_arch_008_research_bars"
down_revision = "0033_arch_007_producer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.research_bar_publication (
        dataset_id UUID PRIMARY KEY, instrument TEXT NOT NULL CHECK(instrument='SHFE.AG2612'),
        source_ref TEXT NOT NULL CHECK(source_ref='tqsdk:kline:v1'),
        purpose TEXT NOT NULL CHECK(purpose='RESEARCH'),
        grant_sha256 TEXT NOT NULL, manifest_sha256 TEXT NOT NULL, content_hash TEXT NOT NULL,
        acquired_at TIMESTAMPTZ NOT NULL, ingested_at TIMESTAMPTZ NOT NULL,
        published_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        metadata JSONB NOT NULL,
        CHECK(acquired_at<=ingested_at AND ingested_at<=published_at))""")
    op.execute("GRANT SELECT ON fao.research_bar_publication TO fao_runtime,fao_agent_worker")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE fao.research_bar_publication")
    op.execute("RESET ROLE")
