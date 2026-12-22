"""Full plan lineage and canonical simulation protection commands."""
from alembic import op

revision = "0030_arch_004_plan_owner"
down_revision = "0029_arch_003_expert_trace"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.arch_trade_intent (
        request_key TEXT PRIMARY KEY, requested_sha256 TEXT NOT NULL, requested JSONB NOT NULL,
        outcome TEXT NOT NULL CHECK(outcome IN ('RESOLVED','DEFER','REJECT')),
        reason TEXT NOT NULL, resolved JSONB, execution_facts JSONB NOT NULL,
        order_id UUID REFERENCES fao.grok_simulation_order(order_id), recorded_at TIMESTAMPTZ NOT NULL)""")
    op.execute("""CREATE TABLE fao.arch_risk_reduction (
        request_key TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL, request JSONB NOT NULL,
        outcome TEXT NOT NULL, reason TEXT NOT NULL, action JSONB, recorded_at TIMESTAMPTZ NOT NULL)""")
    op.execute("ALTER TABLE fao.grok_simulation_lot ADD COLUMN position_version INTEGER NOT NULL DEFAULT 1 CHECK(position_version>0), ADD COLUMN exit_target_quantity NUMERIC")
    op.execute("""ALTER TABLE fao.grok_simulation_order
        ADD COLUMN entry_lower NUMERIC, ADD COLUMN entry_upper NUMERIC, ADD COLUMN execution_plan_id UUID, ADD COLUMN cancel_reason TEXT,
        ADD COLUMN take_profit_price NUMERIC, ADD COLUMN time_limit_at TIMESTAMPTZ,
        ADD COLUMN reduction_request_key TEXT REFERENCES fao.arch_risk_reduction(request_key)""")
    op.execute("GRANT SELECT ON fao.arch_trade_intent,fao.arch_risk_reduction TO fao_runtime")
    op.execute("RESET ROLE")
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("""CREATE TABLE agent_shadow.full_plan_review (
        artifact_ref TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('pre_trade_critic','portfolio','risk')),
        subject_sha256 TEXT NOT NULL, plan_sha256 TEXT NOT NULL, content JSONB NOT NULL,
        content_sha256 TEXT NOT NULL, recorded_at TIMESTAMPTZ NOT NULL, expires_at TIMESTAMPTZ NOT NULL,
        CHECK(expires_at>recorded_at))""")
    op.execute("GRANT SELECT,INSERT ON agent_shadow.full_plan_review TO fao_agent_worker")
    op.execute("GRANT SELECT ON agent_shadow.full_plan_review TO fao_business_owner")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("DROP TABLE IF EXISTS agent_shadow.full_plan_review")
    op.execute("RESET ROLE")
    op.execute("SET ROLE fao_business_owner")
    op.execute("ALTER TABLE fao.grok_simulation_order DROP COLUMN IF EXISTS reduction_request_key")
    op.execute("DROP TABLE fao.arch_risk_reduction, fao.arch_trade_intent")
    op.execute("ALTER TABLE fao.grok_simulation_lot DROP COLUMN position_version, DROP COLUMN exit_target_quantity")
    op.execute("ALTER TABLE fao.grok_simulation_order DROP COLUMN entry_lower, DROP COLUMN entry_upper, DROP COLUMN IF EXISTS execution_plan_id, DROP COLUMN IF EXISTS cancel_reason, DROP COLUMN take_profit_price, DROP COLUMN time_limit_at")
    op.execute("RESET ROLE")
