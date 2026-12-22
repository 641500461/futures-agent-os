"""Evidence-bound Grok pull receipts; no business truth or routing changes."""
from alembic import op

revision = "0032_arch_006_grok_delivery"
down_revision = "0031_arch_005_learning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_channel_receipt (
        outbox_id UUID PRIMARY KEY REFERENCES fao.outbox(outbox_id),
        attempt_number INTEGER NOT NULL CHECK(attempt_number>0), worker_id TEXT NOT NULL,
        content_sha256 TEXT NOT NULL, receipt_ref TEXT NOT NULL,
        delivery_level TEXT NOT NULL CHECK(delivery_level='SENT'), acknowledged_at TIMESTAMPTZ NOT NULL)""")
    op.execute("GRANT SELECT ON fao.grok_channel_receipt TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE fao.grok_channel_receipt")
    op.execute("RESET ROLE")
