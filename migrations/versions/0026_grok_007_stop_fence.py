"""Fence simulation risk while a service stop is in progress.

Revision ID: 0026_grok_007_stop_fence
Revises: 0025_grok_006_strategy_lineage
"""

from alembic import op

revision = "0026_grok_007_stop_fence"
down_revision = "0025_grok_006_strategy_lineage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""ALTER TABLE fao.grok_operator_control
        ADD COLUMN stop_token UUID,
        ADD COLUMN stop_requested_at TIMESTAMPTZ,
        ADD COLUMN stop_ack_token UUID,
        ADD COLUMN stop_ack_at TIMESTAMPTZ,
        ADD CONSTRAINT grok_stop_fence_complete CHECK (
            (stop_token IS NULL AND stop_requested_at IS NULL AND stop_ack_token IS NULL AND stop_ack_at IS NULL)
            OR (stop_token IS NOT NULL AND stop_requested_at IS NOT NULL AND paused
                AND ((stop_ack_token IS NULL AND stop_ack_at IS NULL)
                    OR (stop_ack_token=stop_token AND stop_ack_at IS NOT NULL)))
        )""")
    op.execute("""GRANT UPDATE (stop_token,stop_requested_at,stop_ack_token,stop_ack_at)
        ON fao.grok_operator_control TO fao_runtime""")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""ALTER TABLE fao.grok_operator_control
        DROP CONSTRAINT grok_stop_fence_complete,
        DROP COLUMN stop_ack_at,
        DROP COLUMN stop_ack_token,
        DROP COLUMN stop_requested_at,
        DROP COLUMN stop_token""")
    op.execute("RESET ROLE")
