"""GROK-003 durable local simulation service heartbeat and market outages.

Revision ID: 0013_grok_003_runtime
Revises: 0012_grok_002_simulation
"""

from alembic import op

revision = "0013_grok_003_runtime"
down_revision = "0012_grok_002_simulation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_simulation_service (
        singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
        status TEXT NOT NULL CHECK (status IN ('RUNNING','RECOVERING','STOPPED')),
        started_at TIMESTAMPTZ NOT NULL,
        heartbeat_at TIMESTAMPTZ NOT NULL,
        last_quote_at TIMESTAMPTZ,
        last_snapshot_id UUID,
        updated_at TIMESTAMPTZ NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_simulation_outage (
        outage_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        started_at TIMESTAMPTZ NOT NULL,
        ended_at TIMESTAMPTZ,
        symbol TEXT,
        reason TEXT NOT NULL CHECK (reason IN
            ('SERVICE_RESTART_GAP','CAPTURE_UNAVAILABLE','NO_QUALIFIED_SNAPSHOT')),
        recovered_snapshot_id UUID,
        CHECK (ended_at IS NULL OR ended_at >= started_at),
        CHECK ((ended_at IS NULL) = (recovered_snapshot_id IS NULL))
    )""")
    op.execute("""CREATE UNIQUE INDEX grok_simulation_one_open_outage_per_symbol
        ON fao.grok_simulation_outage (coalesce(symbol, '')) WHERE ended_at IS NULL""")
    op.execute("GRANT SELECT ON fao.grok_simulation_service, fao.grok_simulation_outage TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE IF EXISTS fao.grok_simulation_outage")
    op.execute("DROP TABLE IF EXISTS fao.grok_simulation_service")
    op.execute("RESET ROLE")
