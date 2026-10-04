"""Immutable consumed Q4 marks and account equity valuations for the daily loss gate.

Revision ID: 0024_grok_006_equity_marks
Revises: 0023_grok_006_daily_limits
"""

from alembic import op

revision = "0024_grok_006_equity_marks"
down_revision = "0023_grok_006_daily_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_simulation_market_mark (
        snapshot_id UUID PRIMARY KEY REFERENCES fao.grok_simulation_market_event(snapshot_id),
        consume_seq BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
        instrument TEXT NOT NULL, trading_date DATE NOT NULL,
        as_of TIMESTAMPTZ NOT NULL, bid_price NUMERIC NOT NULL, ask_price NUMERIC NOT NULL,
        CHECK (bid_price > 0 AND ask_price >= bid_price)
    )""")
    op.execute("""CREATE INDEX grok_simulation_market_mark_latest_idx
        ON fao.grok_simulation_market_mark (instrument, consume_seq DESC)""")
    op.execute("""CREATE TABLE fao.grok_simulation_equity_mark (
        snapshot_id UUID PRIMARY KEY REFERENCES fao.grok_simulation_market_mark(snapshot_id),
        account_id UUID NOT NULL REFERENCES fao.grok_simulation_account(account_id),
        trading_date DATE NOT NULL, as_of TIMESTAMPTZ NOT NULL, valued_at TIMESTAMPTZ NOT NULL,
        cash NUMERIC NOT NULL, unrealized_pnl NUMERIC NOT NULL, equity NUMERIC NOT NULL,
        valuation_basis JSONB NOT NULL,
        CHECK (equity = cash + unrealized_pnl)
    )""")
    op.execute("""CREATE INDEX grok_simulation_equity_mark_lookup_idx
        ON fao.grok_simulation_equity_mark (account_id, trading_date, snapshot_id)""")
    op.execute("GRANT SELECT ON fao.grok_simulation_market_mark, fao.grok_simulation_equity_mark TO fao_runtime")
    # An already-running pre-0024 owner has no durable marks. Its cash-only
    # baseline is not a safe daily equity baseline when a lot is open.
    op.execute("""UPDATE fao.grok_simulation_account a SET daily_start_equity=NULL
        WHERE EXISTS (SELECT 1 FROM fao.grok_simulation_lot l WHERE l.account_id=a.account_id)""")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE IF EXISTS fao.grok_simulation_equity_mark")
    op.execute("DROP TABLE IF EXISTS fao.grok_simulation_market_mark")
    op.execute("RESET ROLE")
