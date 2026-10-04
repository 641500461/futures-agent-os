"""Record the governed Bot proposal version and optional research attribution.

Revision ID: 0025_grok_006_strategy_lineage
Revises: 0024_grok_006_equity_marks
"""

from alembic import op

revision = "0025_grok_006_strategy_lineage"
down_revision = "0024_grok_006_equity_marks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""ALTER TABLE fao.grok_simulation_decision
        ADD COLUMN proposal_direction TEXT CHECK (proposal_direction IS NULL OR proposal_direction IN ('LONG','SHORT')),
        ADD COLUMN strategy_version TEXT CHECK (strategy_version IS NULL OR strategy_version='grok-bot-discretionary-v1'),
        ADD COLUMN research_baseline_ref TEXT REFERENCES fao.grok_learning_strategy_baseline(strategy_ref),
        ADD CONSTRAINT grok_decision_strategy_lineage_complete CHECK (
            (strategy_version IS NULL AND proposal_direction IS NULL AND research_baseline_ref IS NULL)
            OR (strategy_version IS NOT NULL AND decision='TRADE' AND proposal_direction IS NOT NULL)
        )""")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""ALTER TABLE fao.grok_simulation_decision
        DROP CONSTRAINT grok_decision_strategy_lineage_complete,
        DROP COLUMN research_baseline_ref,
        DROP COLUMN strategy_version,
        DROP COLUMN proposal_direction""")
    op.execute("RESET ROLE")
