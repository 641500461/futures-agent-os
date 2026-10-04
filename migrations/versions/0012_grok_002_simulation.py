"""GROK-002 fixed account and atomic simulation facts.

Revision ID: 0012_grok_002_simulation
Revises: 0011_v3_010_gate_hardening
"""

from alembic import op

revision = "0012_grok_002_simulation"
down_revision = "0011_v3_010_gate_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_simulation_account (
        singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
        account_id UUID NOT NULL UNIQUE,
        initial_cash NUMERIC NOT NULL CHECK (initial_cash > 0),
        cash NUMERIC NOT NULL, realized_pnl NUMERIC NOT NULL DEFAULT 0,
        fees NUMERIC NOT NULL DEFAULT 0,
        daily_trading_date DATE, daily_start_equity NUMERIC,
        config JSONB NOT NULL, config_sha256 TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_simulation_order (
        order_id UUID PRIMARY KEY, account_id UUID NOT NULL REFERENCES fao.grok_simulation_account(account_id),
        request_key TEXT NOT NULL UNIQUE, request_sha256 TEXT NOT NULL,
        plan_id UUID NOT NULL, plan_sha256 TEXT NOT NULL,
        instrument TEXT NOT NULL, direction TEXT NOT NULL CHECK (direction IN ('LONG','SHORT')),
        quantity NUMERIC NOT NULL CHECK (quantity > 0),
        filled_quantity NUMERIC NOT NULL DEFAULT 0 CHECK (filled_quantity >= 0 AND filled_quantity <= quantity),
        reserved_margin NUMERIC NOT NULL DEFAULT 0 CHECK (reserved_margin >= 0),
        multiplier NUMERIC NOT NULL CHECK (multiplier > 0),
        margin_ratio NUMERIC NOT NULL CHECK (margin_ratio > 0),
        fee_basis TEXT NOT NULL, fee_value NUMERIC NOT NULL CHECK (fee_value >= 0),
        close_fee_basis TEXT NOT NULL, close_fee_value NUMERIC NOT NULL CHECK (close_fee_value >= 0),
        stop_price NUMERIC NOT NULL CHECK (stop_price > 0),
        approved_loss_cap NUMERIC NOT NULL DEFAULT 0 CHECK (approved_loss_cap >= 0),
        risk_policy_ref TEXT NOT NULL, risk_policy_version BIGINT NOT NULL,
        risk_policy_sha256 TEXT NOT NULL,
        accepted_at TIMESTAMPTZ NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('WORKING','PARTIALLY_FILLED','FILLED','CANCELLED')),
        rule_id UUID NOT NULL, rule_version BIGINT NOT NULL, snapshot_sha256 TEXT NOT NULL,
        source_ref TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_simulation_market_event (
        snapshot_id UUID PRIMARY KEY, snapshot_sha256 TEXT NOT NULL,
        observation_id UUID NOT NULL UNIQUE, observation_sha256 TEXT NOT NULL, instrument TEXT NOT NULL,
        event_time TIMESTAMPTZ NOT NULL, available_time TIMESTAMPTZ NOT NULL,
        processed_at TIMESTAMPTZ NOT NULL, source_ref TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('CONSUMED','SKIPPED_STALE','SKIPPED_OUT_OF_ORDER')),
        reason TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_simulation_decision (
        request_key TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL,
        snapshot_sha256 TEXT NOT NULL, decision TEXT NOT NULL CHECK (decision IN ('TRADE','NO_TRADE','DEFER')),
        order_id UUID UNIQUE REFERENCES fao.grok_simulation_order(order_id),
        accepted_at TIMESTAMPTZ NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_simulation_fill (
        fill_id UUID PRIMARY KEY, order_id UUID NOT NULL REFERENCES fao.grok_simulation_order(order_id),
        snapshot_id UUID NOT NULL REFERENCES fao.grok_simulation_market_event(snapshot_id),
        instrument TEXT NOT NULL, direction TEXT NOT NULL,
        quantity NUMERIC NOT NULL CHECK (quantity > 0), price NUMERIC NOT NULL CHECK (price > 0),
        fee NUMERIC NOT NULL CHECK (fee >= 0), filled_at TIMESTAMPTZ NOT NULL,
        rule_id UUID NOT NULL, rule_version BIGINT NOT NULL,
        fill_model TEXT NOT NULL, source_ref TEXT NOT NULL,
        UNIQUE (order_id, snapshot_id)
    )""")
    op.execute("""CREATE TABLE fao.grok_simulation_lot (
        lot_id UUID PRIMARY KEY, account_id UUID NOT NULL REFERENCES fao.grok_simulation_account(account_id),
        source_fill_id UUID NOT NULL UNIQUE REFERENCES fao.grok_simulation_fill(fill_id),
        instrument TEXT NOT NULL, direction TEXT NOT NULL,
        quantity NUMERIC NOT NULL CHECK (quantity > 0), average_price NUMERIC NOT NULL CHECK (average_price > 0),
        multiplier NUMERIC NOT NULL CHECK (multiplier > 0), margin NUMERIC NOT NULL CHECK (margin >= 0),
        stop_price NUMERIC NOT NULL CHECK (stop_price > 0), opened_at TIMESTAMPTZ NOT NULL,
        trading_date DATE NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_simulation_ledger (
        entry_id UUID PRIMARY KEY, account_id UUID NOT NULL REFERENCES fao.grok_simulation_account(account_id),
        fill_id UUID NOT NULL REFERENCES fao.grok_simulation_fill(fill_id),
        entry_type TEXT NOT NULL CHECK (entry_type IN ('FEE','REALIZED_PNL')),
        amount NUMERIC NOT NULL, currency TEXT NOT NULL DEFAULT 'CNY', recorded_at TIMESTAMPTZ NOT NULL,
        UNIQUE (fill_id, entry_type)
    )""")
    op.execute(
        "GRANT SELECT ON fao.grok_simulation_account, fao.grok_simulation_order, fao.grok_simulation_decision, fao.grok_simulation_market_event, fao.grok_simulation_fill, fao.grok_simulation_lot, fao.grok_simulation_ledger TO fao_runtime"
    )
    # The dedicated local service runs as the business owner. Agent/checkpoint
    # roles have read-only access through the later operator command boundary.
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    for name in ("ledger", "lot", "fill", "market_event", "decision", "order", "account"):
        op.execute(f"DROP TABLE IF EXISTS fao.grok_simulation_{name}")
    op.execute("RESET ROLE")
