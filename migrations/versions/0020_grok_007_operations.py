"""GROK-007 daily report work, per-instrument marks, and Bot routine check-ins.

Revision ID: 0020_grok_007_operations
Revises: 0019_grok_006_research_baseline
"""

from alembic import op

revision = "0020_grok_007_operations"
down_revision = "0019_grok_006_research_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("ALTER TABLE fao.grok_operator_work DROP CONSTRAINT grok_operator_work_kind_check")
    op.execute("""ALTER TABLE fao.grok_operator_work ADD CONSTRAINT grok_operator_work_kind_check
        CHECK (kind IN ('RESEARCH_CONTEXT','TRADE_REVIEW','DAILY_REPORT'))""")
    op.execute("""CREATE TABLE fao.grok_operator_mark (
        instrument TEXT PRIMARY KEY,
        snapshot_id UUID NOT NULL,
        bid_price NUMERIC NOT NULL CHECK (bid_price > 0),
        ask_price NUMERIC NOT NULL CHECK (ask_price >= bid_price),
        as_of TIMESTAMPTZ NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_operator_daily_report (
        trading_date DATE PRIMARY KEY,
        window_start TIMESTAMPTZ NOT NULL,
        window_end TIMESTAMPTZ NOT NULL UNIQUE CHECK (window_end > window_start),
        report JSONB NOT NULL,
        report_sha256 CHAR(64) NOT NULL,
        generated_at TIMESTAMPTZ NOT NULL CHECK (generated_at >= window_end)
    )""")
    op.execute("""CREATE TABLE fao.grok_operator_routine_run (
        request_id TEXT PRIMARY KEY REFERENCES fao.grok_operator_command(request_id),
        submitted_at TIMESTAMPTZ NOT NULL,
        processed_at TIMESTAMPTZ NOT NULL CHECK (processed_at >= submitted_at),
        state_digest CHAR(64) NOT NULL,
        notified BOOLEAN NOT NULL
    )""")
    op.execute("CREATE INDEX grok_operator_routine_run_time ON fao.grok_operator_routine_run (submitted_at)")
    op.execute(
        "GRANT SELECT ON fao.grok_operator_mark, fao.grok_operator_daily_report, "
        "fao.grok_operator_routine_run TO fao_runtime"
    )
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    for table in ("routine_run", "daily_report", "mark"):
        op.execute(f"DROP TABLE IF EXISTS fao.grok_operator_{table}")
    op.execute("DELETE FROM fao.grok_operator_work WHERE kind='DAILY_REPORT'")
    op.execute("ALTER TABLE fao.grok_operator_work DROP CONSTRAINT grok_operator_work_kind_check")
    op.execute("""ALTER TABLE fao.grok_operator_work ADD CONSTRAINT grok_operator_work_kind_check
        CHECK (kind IN ('RESEARCH_CONTEXT','TRADE_REVIEW'))""")
    op.execute("RESET ROLE")
