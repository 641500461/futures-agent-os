"""Make publication and reference constraints validate identifiers, not pilot values."""

from alembic import op

revision = "0038_arch008_instrument_scope"
down_revision = "0037_arch_008_contract_reference"
branch_labels = None
depends_on = None

EXACT_CONTRACT = "instrument ~ '^[A-Z]+[.][A-Z]+[0-9]+$'"


def upgrade() -> None:
    op.execute("SET ROLE fao_business_owner")
    op.execute(f"""ALTER TABLE fao.research_bar_publication
        DROP CONSTRAINT research_bar_publication_instrument_check,
        ADD CONSTRAINT research_bar_publication_instrument_check CHECK({EXACT_CONTRACT})""")
    op.execute(f"""ALTER TABLE fao.contract_reference_parameter
        DROP CONSTRAINT contract_reference_parameter_instrument_check,
        DROP CONSTRAINT contract_reference_parameter_decision_scope_check,
        ADD CONSTRAINT contract_reference_parameter_instrument_check CHECK({EXACT_CONTRACT}),
        ADD CONSTRAINT contract_reference_parameter_decision_scope_check CHECK(btrim(decision_scope) <> '')""")
    op.execute("RESET ROLE")


def downgrade() -> None:
    # PostgreSQL rejects rollback with newly supported rows. Retain all existing evidence.
    op.execute("SET ROLE fao_business_owner")
    op.execute("""ALTER TABLE fao.contract_reference_parameter
        DROP CONSTRAINT contract_reference_parameter_instrument_check,
        DROP CONSTRAINT contract_reference_parameter_decision_scope_check,
        ADD CONSTRAINT contract_reference_parameter_instrument_check CHECK(instrument IN ('DCE.LH2701','DCE.I2701')),
        ADD CONSTRAINT contract_reference_parameter_decision_scope_check CHECK(decision_scope='main-lh-i-simulation')""")
    op.execute("""ALTER TABLE fao.research_bar_publication
        DROP CONSTRAINT research_bar_publication_instrument_check,
        ADD CONSTRAINT research_bar_publication_instrument_check CHECK(instrument='SHFE.AG2612')""")
    op.execute("RESET ROLE")
