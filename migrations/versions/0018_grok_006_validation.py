"""GROK-006 immutable candidate assessments and proposal-only upgrades.

Revision ID: 0018_grok_006_validation
Revises: 0017_grok_006_experiment
"""

from alembic import op

revision = "0018_grok_006_validation"
down_revision = "0017_grok_006_experiment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("""CREATE TABLE fao.grok_learning_validation (
        validation_id UUID PRIMARY KEY,
        candidate_id UUID NOT NULL REFERENCES fao.grok_learning_lesson_candidate(candidate_id),
        experiment_sha256 CHAR(64) NOT NULL REFERENCES fao.grok_learning_experiment(content_sha256),
        candidate_sha256 CHAR(64) NOT NULL,
        verdict TEXT NOT NULL CHECK (verdict IN ('PASS','REJECT','DEFER')),
        reason_codes JSONB NOT NULL,
        source_refs JSONB NOT NULL,
        content_sha256 CHAR(64) NOT NULL UNIQUE,
        recorded_at TIMESTAMPTZ NOT NULL,
        UNIQUE (candidate_id,experiment_sha256),
        CHECK (jsonb_typeof(reason_codes)='array'),
        CHECK (jsonb_typeof(source_refs)='array' AND jsonb_array_length(source_refs)>0)
    )""")
    op.execute("""CREATE TABLE fao.grok_learning_upgrade_suggestion (
        suggestion_id UUID PRIMARY KEY,
        request_id TEXT NOT NULL UNIQUE REFERENCES fao.grok_operator_command(request_id),
        candidate_id UUID NOT NULL REFERENCES fao.grok_learning_lesson_candidate(candidate_id),
        validation_id UUID NOT NULL REFERENCES fao.grok_learning_validation(validation_id),
        recommendation TEXT NOT NULL CHECK (recommendation IN ('PROPOSE_VERSION','RESEARCH_MORE')),
        baseline_strategy_ref TEXT NOT NULL,
        config_changes JSONB NOT NULL,
        rationale TEXT NOT NULL,
        source_refs JSONB NOT NULL,
        content_sha256 CHAR(64) NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'PROPOSED' CHECK (status='PROPOSED'),
        activation_allowed BOOLEAN NOT NULL DEFAULT FALSE CHECK (NOT activation_allowed),
        created_at TIMESTAMPTZ NOT NULL,
        CHECK (jsonb_typeof(config_changes)='object'),
        CHECK (jsonb_typeof(source_refs)='array' AND jsonb_array_length(source_refs)>0)
    )""")
    op.execute("CREATE INDEX grok_learning_validation_candidate ON fao.grok_learning_validation (candidate_id,recorded_at)")
    op.execute("CREATE INDEX grok_learning_upgrade_candidate ON fao.grok_learning_upgrade_suggestion (candidate_id,created_at)")
    op.execute("GRANT SELECT ON fao.grok_learning_validation, fao.grok_learning_upgrade_suggestion TO fao_runtime")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute("DROP TABLE IF EXISTS fao.grok_learning_upgrade_suggestion")
    op.execute("DROP TABLE IF EXISTS fao.grok_learning_validation")
    op.execute("RESET ROLE")
