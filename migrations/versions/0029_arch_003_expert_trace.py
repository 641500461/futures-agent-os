"""Durable bounded specialist traces; no business facts or trading writes."""

from alembic import op

revision = "0029_arch_003_expert_trace"
down_revision = "0028_arch_002_shadow_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("""CREATE TABLE agent_shadow.expert_trace (
        run_id UUID NOT NULL REFERENCES agent_checkpoint.v3_autonomy_workflow_run(run_id),
        task_key TEXT NOT NULL, request_sha256 TEXT NOT NULL,
        content JSONB NOT NULL, content_sha256 TEXT NOT NULL,
        recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (run_id,task_key))""")
    op.execute("GRANT SELECT,INSERT ON agent_shadow.expert_trace TO fao_agent_worker")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("DROP TABLE agent_shadow.expert_trace")
    op.execute("RESET ROLE")
