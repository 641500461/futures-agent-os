"""Durable first quote daily limits and sticky per-contract conflicts.

Revision ID: 0023_grok_006_daily_limits
Revises: 0022_grok_006_instrument_context
"""

from alembic import op

revision = "0023_grok_006_daily_limits"
down_revision = "0022_grok_006_instrument_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_daily_price_limit (
        instrument TEXT NOT NULL, trading_date DATE NOT NULL,
        fact_sha256 CHAR(64) NOT NULL, policy_sha256 CHAR(64) NOT NULL,
        economic_sha256 CHAR(64) NOT NULL, source_quote_sha256 CHAR(64) NOT NULL,
        source_ref TEXT NOT NULL, source_time TIMESTAMPTZ NOT NULL,
        acquired_at TIMESTAMPTZ NOT NULL CHECK (acquired_at >= source_time),
        lower_limit NUMERIC NOT NULL, upper_limit NUMERIC NOT NULL,
        derived_rule_id UUID NOT NULL, derived_rule_sha256 CHAR(64) NOT NULL,
        first_snapshot_id UUID NOT NULL REFERENCES fao.grok_simulation_market_event(snapshot_id)
            DEFERRABLE INITIALLY DEFERRED,
        PRIMARY KEY (instrument, trading_date),
        CHECK (lower_limit > 0 AND lower_limit < upper_limit)
    )""")
    op.execute("""CREATE TABLE fao.grok_daily_price_limit_conflict (
        conflict_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        instrument TEXT NOT NULL, trading_date DATE NOT NULL,
        accepted_fact_sha256 CHAR(64) NOT NULL, rejected_fact_sha256 CHAR(64) NOT NULL,
        rejected_snapshot_id UUID, detected_at TIMESTAMPTZ NOT NULL,
        UNIQUE (instrument, trading_date, rejected_fact_sha256)
    )""")
    op.execute("GRANT SELECT ON fao.grok_daily_price_limit, fao.grok_daily_price_limit_conflict TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE IF EXISTS fao.grok_daily_price_limit_conflict")
    op.execute("DROP TABLE IF EXISTS fao.grok_daily_price_limit")
    op.execute("RESET ROLE")
