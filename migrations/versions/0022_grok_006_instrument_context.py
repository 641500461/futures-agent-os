"""Keep the latest qualified operator context for each actual contract.

Revision ID: 0022_grok_006_instrument_context
Revises: 0021_grok_007_weekly_comparison
"""

from alembic import op

revision = "0022_grok_006_instrument_context"
down_revision = "0021_grok_007_weekly_comparison"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_operator_context_by_instrument (
        instrument TEXT PRIMARY KEY,
        snapshot_id UUID NOT NULL,
        snapshot_sha256 CHAR(64) NOT NULL,
        payload JSONB NOT NULL,
        as_of TIMESTAMPTZ NOT NULL,
        published_at TIMESTAMPTZ NOT NULL CHECK (published_at >= as_of)
    )""")
    op.execute("GRANT SELECT ON fao.grok_operator_context_by_instrument TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE IF EXISTS fao.grok_operator_context_by_instrument")
    op.execute("RESET ROLE")
