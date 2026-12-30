"""Proposal reference parameters, separate from execution rule authority."""

from alembic import op

revision = "0037_arch_008_contract_reference"
down_revision = "0036_arch_008_research_refresh"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.contract_reference_parameter (
        reference_sha256 TEXT PRIMARY KEY CHECK(reference_sha256 ~ '^[0-9a-f]{64}$'),
        instrument TEXT NOT NULL CHECK(instrument IN ('DCE.LH2701','DCE.I2701')),
        decision_scope TEXT NOT NULL CHECK(decision_scope='main-lh-i-simulation'),
        acquired_at TIMESTAMPTZ NOT NULL,
        published_at TIMESTAMPTZ,
        recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        source_url TEXT NOT NULL, source_ref TEXT NOT NULL,
        source_updated_text TEXT,
        payload JSONB NOT NULL,
        CHECK(published_at IS NULL OR published_at<=acquired_at))""")
    op.execute("CREATE INDEX ON fao.contract_reference_parameter (decision_scope,instrument,acquired_at DESC)")
    op.execute("GRANT SELECT ON fao.contract_reference_parameter TO fao_runtime,fao_agent_worker")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE fao.contract_reference_parameter")
    op.execute("RESET ROLE")
