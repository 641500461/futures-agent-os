"""Explicit revocable standing simulation authority; historical deadlines stay fixed."""

from alembic import op
from sqlalchemy import text

revision = "0040_arch008_standing_authority"
down_revision = "0039_arch008_feishu_private"
branch_labels = None
depends_on = None

# These functions own the existing finite authorization protocol. Only source
# Mandate/Mode expiry predicates change. Basis, reservation, receipt, approval,
# snapshot, and health deadlines remain mandatory and finite.
FUNCTIONS = (
    "issue_mandate_basis",
    "reserve_risk_budget",
    "issue_autonomy_gate_receipt",
    "consume_autonomy_gate_receipt",
    "transition_simulation_autonomy_mandate",
    "expire_simulation_autonomy_mandate",
    "composite_pause",
    "composite_resume",
    "retire_autonomy_mode_binding",
)


def _rewrite(standing: bool) -> None:
    c = op.get_bind()
    for name in FUNCTIONS:
        definition = c.execute(
            text(
                "SELECT pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='fao' AND p.proname=:name"
            ),
            {"name": name},
        ).scalar_one()
        replacements = {
            "m.expires_at>authoritative_now": "(m.expires_at IS NULL OR m.expires_at>authoritative_now)",
            "m.expires_at<=authoritative_now": "(m.expires_at IS NOT NULL AND m.expires_at<=authoritative_now)",
            "p_expires>m.expires_at": "(m.expires_at IS NOT NULL AND p_expires>m.expires_at)",
            "p_expires>bind.expires_at": "(bind.expires_at IS NOT NULL AND p_expires>bind.expires_at)",
            "x.expires_at>bind.expires_at": "(bind.expires_at IS NOT NULL AND x.expires_at>bind.expires_at)",
            "authoritative_now<m.expires_at": "(m.expires_at IS NULL OR authoritative_now<m.expires_at)",
            "authoritative_now<b.expires_at": "(b.expires_at IS NULL OR authoritative_now<b.expires_at)",
        }
        if name in {"composite_pause", "composite_resume"}:
            replacements["b.expires_at<=authoritative_now"] = (
                "(b.expires_at IS NOT NULL AND b.expires_at<=authoritative_now)"
            )
        # In these four SELECT statements the unqualified column is explicitly
        # from the source authority table, never a derived per-intent artifact.
        if name in {"issue_autonomy_gate_receipt", "consume_autonomy_gate_receipt"}:
            replacements["status='ACTIVE' AND expires_at>authoritative_now AND simulation_account_id"] = (
                "status='ACTIVE' AND (expires_at IS NULL OR expires_at>authoritative_now) AND simulation_account_id"
            )
            replacements["mode='AUTONOMOUS_SIMULATION' AND expires_at>authoritative_now AND qualified_artifact_ref"] = (
                "mode='AUTONOMOUS_SIMULATION' AND (expires_at IS NULL OR expires_at>authoritative_now) AND qualified_artifact_ref"
            )
        for old, new in replacements.items():
            definition = definition.replace(old, new) if standing else definition.replace(new, old)
        c.execute(text(definition))


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("ALTER TABLE fao.simulation_autonomy_mandate ALTER COLUMN expires_at DROP NOT NULL")
    op.execute("ALTER TABLE fao.autonomy_mode_binding ALTER COLUMN expires_at DROP NOT NULL")
    op.execute("ALTER TABLE fao.simulation_autonomy_mandate DROP CONSTRAINT ck_v014_mandate_expiry")
    op.execute(
        "ALTER TABLE fao.simulation_autonomy_mandate ADD CONSTRAINT ck_v014_mandate_expiry CHECK ((expires_at IS NOT NULL AND expires_at>created_at) OR (expires_at IS NULL AND status<>'EXPIRED' AND environment='sim_prod'))"
    )
    op.execute("ALTER TABLE fao.autonomy_mode_binding DROP CONSTRAINT ck_v014_binding_temporal")
    op.execute(
        "ALTER TABLE fao.autonomy_mode_binding ADD CONSTRAINT ck_v014_binding_temporal CHECK ((expires_at IS NULL AND binding_status<>'EXPIRED' AND account_id IS NOT NULL AND mandate_id IS NOT NULL AND (mode='AUTONOMOUS_SIMULATION' OR (mode='PAUSED' AND previous_mode='AUTONOMOUS_SIMULATION'))) OR (expires_at IS NOT NULL AND ((binding_status='ACTIVE' AND expires_at>recorded_at) OR (binding_status='EXPIRED' AND recorded_at>=expires_at) OR (binding_status='SUPERSEDED' AND recorded_at<expires_at))))"
    )
    _rewrite(True)
    op.execute("RESET ROLE")


def downgrade() -> None:
    # Refuse destructive conversion of standing authority to an invented date.
    op.execute("SET ROLE fao_business_owner")
    op.execute("ALTER TABLE fao.simulation_autonomy_mandate ALTER COLUMN expires_at SET NOT NULL")
    op.execute("ALTER TABLE fao.autonomy_mode_binding ALTER COLUMN expires_at SET NOT NULL")
    _rewrite(False)
    op.execute("ALTER TABLE fao.simulation_autonomy_mandate DROP CONSTRAINT ck_v014_mandate_expiry")
    op.execute(
        "ALTER TABLE fao.simulation_autonomy_mandate ADD CONSTRAINT ck_v014_mandate_expiry CHECK (expires_at>created_at)"
    )
    op.execute("ALTER TABLE fao.autonomy_mode_binding DROP CONSTRAINT ck_v014_binding_temporal")
    op.execute(
        "ALTER TABLE fao.autonomy_mode_binding ADD CONSTRAINT ck_v014_binding_temporal CHECK ((binding_status='ACTIVE' AND expires_at>recorded_at) OR (binding_status='EXPIRED' AND recorded_at>=expires_at) OR (binding_status='SUPERSEDED' AND recorded_at<expires_at))"
    )
    op.execute("RESET ROLE")
