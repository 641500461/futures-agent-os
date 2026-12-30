"""GROK-004 durable Bot work items with bounded claims.

Revision ID: 0015_grok_004_work_items
Revises: 0014_grok_004_operator
"""

from alembic import op

revision = "0015_grok_004_work_items"
down_revision = "0014_grok_004_operator"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_operator_work (
        work_id UUID PRIMARY KEY,
        dedupe_key TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL CHECK (kind IN ('RESEARCH_CONTEXT','TRADE_REVIEW')),
        status TEXT NOT NULL CHECK (status IN ('PENDING','CLAIMED','COMPLETED','FAILED','EXPIRED')),
        payload JSONB NOT NULL,
        due_at TIMESTAMPTZ NOT NULL,
        expires_at TIMESTAMPTZ,
        claim_request_id TEXT,
        lease_until TIMESTAMPTZ,
        outcome JSONB,
        created_at TIMESTAMPTZ NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL,
        CHECK ((status='CLAIMED') = (lease_until IS NOT NULL)),
        CHECK (expires_at IS NULL OR expires_at>due_at)
    )""")
    op.execute("""CREATE INDEX grok_operator_work_claimable
        ON fao.grok_operator_work (status,due_at,work_id)""")
    op.execute("GRANT SELECT ON fao.grok_operator_work TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE IF EXISTS fao.grok_operator_work")
    op.execute("RESET ROLE")
