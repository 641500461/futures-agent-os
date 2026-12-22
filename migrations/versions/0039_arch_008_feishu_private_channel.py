"""Record the private channel projection and Feishu provider receipts."""

from alembic import op

revision = "0039_arch008_feishu_private"
down_revision = "0038_arch008_instrument_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.feishu_main_push_state (
        binding_key TEXT PRIMARY KEY,
        account_id UUID NOT NULL,
        decision_scope TEXT NOT NULL,
        conversation_id TEXT NOT NULL,
        state JSONB NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
    )""")
    op.execute("ALTER TABLE fao.outbox_delivery_attempt ADD COLUMN provider_message_id TEXT")
    op.execute("""CREATE UNIQUE INDEX feishu_delivery_provider_message
        ON fao.outbox_delivery_attempt(provider_message_id) WHERE provider_message_id IS NOT NULL""")
    op.execute("GRANT SELECT, INSERT, UPDATE ON fao.feishu_main_push_state TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("ALTER TABLE fao.outbox_delivery_attempt DROP COLUMN provider_message_id")
    op.execute("DROP TABLE fao.feishu_main_push_state")
    op.execute("RESET ROLE")
