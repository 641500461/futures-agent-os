"""GROK-004 durable operator command, task, and result outbox.

Revision ID: 0014_grok_004_operator
Revises: 0013_grok_003_runtime
"""

from alembic import op

revision = "0014_grok_004_operator"
down_revision = "0013_grok_003_runtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_operator_command (
        request_id TEXT PRIMARY KEY,
        command TEXT NOT NULL,
        payload JSONB NOT NULL,
        content_sha256 CHAR(64) NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('PENDING','COMPLETED','FAILED')),
        submitted_at TIMESTAMPTZ NOT NULL,
        processed_at TIMESTAMPTZ,
        error_code TEXT,
        result JSONB,
        CHECK ((status='PENDING') = (processed_at IS NULL))
    )""")
    op.execute("""CREATE TABLE fao.grok_operator_task (
        task_id UUID PRIMARY KEY,
        request_id TEXT NOT NULL UNIQUE REFERENCES fao.grok_operator_command(request_id),
        status TEXT NOT NULL CHECK (status IN ('PENDING','COMPLETED','FAILED')),
        created_at TIMESTAMPTZ NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_operator_outbox (
        event_id UUID PRIMARY KEY,
        task_id UUID NOT NULL UNIQUE REFERENCES fao.grok_operator_task(task_id),
        event_type TEXT NOT NULL,
        payload JSONB NOT NULL,
        created_at TIMESTAMPTZ NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_operator_control (
        singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
        paused BOOLEAN NOT NULL DEFAULT FALSE,
        updated_at TIMESTAMPTZ NOT NULL,
        request_id TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_operator_context (
        singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
        snapshot_id UUID NOT NULL,
        snapshot_sha256 CHAR(64) NOT NULL,
        payload JSONB NOT NULL,
        published_at TIMESTAMPTZ NOT NULL
    )""")
    op.execute("""CREATE TABLE fao.grok_operator_review (
        review_id UUID PRIMARY KEY,
        request_id TEXT NOT NULL UNIQUE REFERENCES fao.grok_operator_command(request_id),
        fill_id UUID NOT NULL REFERENCES fao.grok_simulation_fill(fill_id),
        judgment JSONB NOT NULL,
        submitted_at TIMESTAMPTZ NOT NULL,
        UNIQUE (fill_id)
    )""")
    op.execute("GRANT SELECT, INSERT ON fao.grok_operator_command, fao.grok_operator_task TO fao_runtime")
    op.execute(
        "GRANT SELECT ON fao.grok_operator_outbox, fao.grok_operator_control, fao.grok_operator_context, fao.grok_operator_review TO fao_runtime"
    )
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    for table in ("review", "context", "control", "outbox", "task", "command"):
        op.execute(f"DROP TABLE IF EXISTS fao.grok_operator_{table}")
    op.execute("RESET ROLE")
