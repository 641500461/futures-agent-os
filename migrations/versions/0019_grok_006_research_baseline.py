"""Register immutable research-only strategy baselines for GROK-006 proposals.

Revision ID: 0019_grok_006_research_baseline
Revises: 0018_grok_006_validation
"""

from alembic import op

revision = "0019_grok_006_research_baseline"
down_revision = "0018_grok_006_validation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_learning_strategy_baseline (
        strategy_ref TEXT PRIMARY KEY CHECK (strategy_ref ~ '^strategy-version://[0-9a-f]{64}$'),
        experiment_sha256 CHAR(64) NOT NULL UNIQUE REFERENCES fao.grok_learning_experiment(content_sha256),
        hypothesis_ref TEXT NOT NULL,
        plan_ref TEXT NOT NULL,
        instrument TEXT NOT NULL,
        dataset_manifest_sha256 CHAR(64) NOT NULL,
        source_code_ref TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'REGISTERED_RESEARCH_ONLY' CHECK (state='REGISTERED_RESEARCH_ONLY'),
        activation_allowed BOOLEAN NOT NULL DEFAULT FALSE CHECK (NOT activation_allowed),
        registered_at TIMESTAMPTZ NOT NULL
    )""")
    op.execute("GRANT SELECT ON fao.grok_learning_strategy_baseline TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE IF EXISTS fao.grok_learning_strategy_baseline")
    op.execute("RESET ROLE")
