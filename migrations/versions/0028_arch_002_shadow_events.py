"""Bounded source-event cooldown for ARCH-002 shadow only."""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision = "0028_arch_002_shadow_events"
down_revision: str | Sequence[str] | None = "0027_arch_002_shadow"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute(
        """CREATE TABLE agent_shadow.event_cooldown (
          cooldown_key TEXT PRIMARY KEY,
          source_event_ref TEXT NOT NULL,
          run_id UUID NOT NULL UNIQUE REFERENCES agent_checkpoint.v3_autonomy_workflow_run(run_id),
          recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )"""
    )
    op.execute("GRANT SELECT,INSERT ON agent_shadow.event_cooldown TO fao_agent_worker")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("DROP TABLE agent_shadow.event_cooldown")
    op.execute("RESET ROLE")
