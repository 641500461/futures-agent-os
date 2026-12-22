"""Stable decision-scope producer fencing and recoverable legacy work transition."""

from alembic import op

revision = "0033_arch_007_producer"
down_revision = "0032_arch_006_grok_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.arch_producer_binding (
        account_id UUID NOT NULL, decision_scope TEXT NOT NULL,
        producer_id TEXT NOT NULL, config_version TEXT NOT NULL,
        generation BIGINT NOT NULL CHECK(generation>0),
        state TEXT NOT NULL CHECK(state IN ('ACTIVE','SHADOW','PAUSED_NEW_OPEN')),
        evidence_ref TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
        PRIMARY KEY(account_id,decision_scope))""")
    op.execute("""CREATE TABLE fao.arch_producer_strategy (
        account_id UUID NOT NULL, strategy_ref TEXT NOT NULL, decision_scope TEXT NOT NULL,
        PRIMARY KEY(account_id,strategy_ref),
        FOREIGN KEY(account_id,decision_scope) REFERENCES fao.arch_producer_binding(account_id,decision_scope))""")
    op.execute("""CREATE TABLE fao.arch_producer_history (
        account_id UUID NOT NULL, decision_scope TEXT NOT NULL, generation BIGINT NOT NULL,
        content JSONB NOT NULL, recorded_at TIMESTAMPTZ NOT NULL,
        PRIMARY KEY(account_id,decision_scope,generation))""")
    op.execute("""CREATE TABLE fao.arch_legacy_work_transfer (
        work_id UUID PRIMARY KEY REFERENCES fao.grok_operator_work(work_id),
        account_id UUID NOT NULL,decision_scope TEXT NOT NULL,generation BIGINT NOT NULL,
        disposition TEXT NOT NULL CHECK(disposition IN ('RESEARCH_REVOKED','PRESERVED_DELIVERY_PENDING')),
        source_snapshot JSONB NOT NULL, recorded_at TIMESTAMPTZ NOT NULL)""")
    op.execute("ALTER TABLE fao.grok_operator_command ADD COLUMN producer_claim JSONB")
    op.execute("ALTER TABLE fao.grok_simulation_order ADD COLUMN producer_claim JSONB")
    op.execute(
        "GRANT SELECT ON fao.arch_producer_binding,fao.arch_producer_strategy,fao.arch_producer_history,fao.arch_legacy_work_transfer TO fao_runtime"
    )
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("ALTER TABLE fao.grok_simulation_order DROP COLUMN producer_claim")
    op.execute("ALTER TABLE fao.grok_operator_command DROP COLUMN producer_claim")
    op.execute(
        "DROP TABLE fao.arch_legacy_work_transfer,fao.arch_producer_history,fao.arch_producer_strategy,fao.arch_producer_binding"
    )
    op.execute("RESET ROLE")
