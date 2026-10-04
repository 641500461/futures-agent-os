"""GROK-007 weekly strategy comparison reports and Bot work.

Revision ID: 0021_grok_007_weekly_comparison
Revises: 0020_grok_007_operations
"""

from alembic import op

revision = "0021_grok_007_weekly_comparison"
down_revision = "0020_grok_007_operations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("ALTER TABLE fao.grok_operator_work DROP CONSTRAINT grok_operator_work_kind_check")
    op.execute("""ALTER TABLE fao.grok_operator_work ADD CONSTRAINT grok_operator_work_kind_check
        CHECK (kind IN ('RESEARCH_CONTEXT','TRADE_REVIEW','DAILY_REPORT','STRATEGY_COMPARISON'))""")
    op.execute("""CREATE TABLE fao.grok_operator_weekly_report (
        week_ending DATE PRIMARY KEY CHECK (extract(isodow FROM week_ending) = 6),
        window_start TIMESTAMPTZ NOT NULL,
        window_end TIMESTAMPTZ NOT NULL UNIQUE CHECK (window_end > window_start),
        report JSONB NOT NULL,
        report_sha256 CHAR(64) NOT NULL,
        generated_at TIMESTAMPTZ NOT NULL CHECK (generated_at >= window_end)
    )""")
    op.execute("GRANT SELECT ON fao.grok_operator_weekly_report TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE IF EXISTS fao.grok_operator_weekly_report")
    op.execute("DELETE FROM fao.grok_operator_work WHERE kind='STRATEGY_COMPARISON'")
    op.execute("ALTER TABLE fao.grok_operator_work DROP CONSTRAINT grok_operator_work_kind_check")
    op.execute("""ALTER TABLE fao.grok_operator_work ADD CONSTRAINT grok_operator_work_kind_check
        CHECK (kind IN ('RESEARCH_CONTEXT','TRADE_REVIEW','DAILY_REPORT'))""")
    op.execute("RESET ROLE")
