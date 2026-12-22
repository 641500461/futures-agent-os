#!/bin/sh
set -eu
cd /Users/qiu/work/futures-agent-os
out=evidence/arch-008/2026-11-17/reference-cost-inputs/independent-review
review_db="fao_arch008_reference_review_$$"
createdb -h /tmp -U qiu "$review_db"
trap 'dropdb -h /tmp -U qiu "$review_db"' EXIT
export FAO_DATABASE_URL="postgresql+psycopg://qiu@/$review_db?host=/tmp"
export PYTHONPATH="$PWD/src"
.venv/bin/alembic upgrade 0037_arch_008_contract_reference
.venv/bin/python "$out/db_probe.py"
.venv/bin/alembic downgrade 0036_arch_008_research_refresh
.venv/bin/python -c 'import os; from sqlalchemy import create_engine,text; e=create_engine(os.environ["FAO_DATABASE_URL"]); c=e.connect(); assert c.execute(text("SELECT to_regclass('\''fao.contract_reference_parameter'\'')")).scalar_one() is None; c.close()'
.venv/bin/alembic upgrade 0037_arch_008_contract_reference
.venv/bin/python "$out/db_probe.py"
