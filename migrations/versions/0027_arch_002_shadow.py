"""Isolated ARCH-002 research shadow artifacts and Main binding.

Apply only to a dedicated shadow database. No production migration is part of
ARCH-002 activation.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision = "0027_arch_002_shadow"
down_revision: str | Sequence[str] | None = "0026_grok_007_stop_fence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA agent_shadow AUTHORIZATION fao_checkpoint_owner")
    op.execute("SET ROLE fao_checkpoint_owner")
    op.execute("GRANT USAGE ON SCHEMA agent_shadow TO fao_agent_worker")
    op.execute(
        """CREATE TABLE agent_shadow.main_profile (
          profile_id TEXT NOT NULL,
          revision INTEGER NOT NULL CHECK(revision>0),
          profile JSONB NOT NULL,
          profile_sha256 TEXT NOT NULL CHECK(profile_sha256 ~ '^[0-9a-f]{64}$'),
          qualification_context_sha256 TEXT NOT NULL CHECK(qualification_context_sha256 ~ '^[0-9a-f]{64}$'),
          qualification_receipt JSONB NOT NULL,
          qualified_at TIMESTAMPTZ NOT NULL,
          PRIMARY KEY(profile_id,revision)
        )"""
    )
    op.execute(
        """CREATE TABLE agent_shadow.main_binding (
          account_id TEXT NOT NULL,
          decision_scope TEXT NOT NULL,
          profile_id TEXT NOT NULL,
          profile_revision INTEGER NOT NULL,
          mode TEXT NOT NULL CHECK(mode='SHADOW'),
          activation_version INTEGER NOT NULL CHECK(activation_version>0),
          active_from TIMESTAMPTZ NOT NULL,
          active_until TIMESTAMPTZ NOT NULL CHECK(active_until>active_from),
          revoked_at TIMESTAMPTZ,
          PRIMARY KEY(account_id,decision_scope),
          FOREIGN KEY(profile_id,profile_revision) REFERENCES agent_shadow.main_profile(profile_id,revision)
        )"""
    )
    op.execute(
        """CREATE TABLE agent_shadow.artifact (
          run_id UUID NOT NULL,
          kind TEXT NOT NULL CHECK(kind IN ('SNAPSHOT','OPPORTUNITY_SCAN')),
          content JSONB NOT NULL,
          content_sha256 TEXT NOT NULL CHECK(content_sha256 ~ '^[0-9a-f]{64}$'),
          recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
          PRIMARY KEY(run_id,kind)
        )"""
    )
    op.execute(
        """CREATE TABLE agent_shadow.summary_outbox (
          run_id UUID PRIMARY KEY,
          artifact_sha256 TEXT NOT NULL,
          decision TEXT NOT NULL CHECK(decision IN ('NO_TRADE','DEFER')),
          summary TEXT NOT NULL,
          delivery_state TEXT NOT NULL DEFAULT 'RECORDED' CHECK(delivery_state='RECORDED'),
          recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )"""
    )
    for table in ("main_profile", "main_binding", "artifact", "summary_outbox"):
        op.execute(f"GRANT SELECT,INSERT,UPDATE ON agent_shadow.{table} TO fao_agent_worker")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_checkpoint_owner")
    for table in ("summary_outbox", "artifact", "main_binding", "main_profile"):
        op.execute(f"DROP TABLE agent_shadow.{table}")
    op.execute("DROP SCHEMA agent_shadow")
    op.execute("RESET ROLE")
