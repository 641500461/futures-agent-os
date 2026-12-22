#!/bin/sh
set -eu
cd /Users/qiu/work/futures-agent-os
resume_review_db="fao_arch004_shadow_resume_review_$$"
createdb -h /tmp -U qiu "$resume_review_db"
trap 'dropdb -h /tmp -U qiu "$resume_review_db"' EXIT
export ARCH008_DEPLOYMENT_TEST_DB_URL="postgresql+psycopg://qiu@/$resume_review_db?host=/tmp"
FAO_DATABASE_URL="$ARCH008_DEPLOYMENT_TEST_DB_URL" .venv/bin/alembic upgrade head
.venv/bin/python -m pytest -q evidence/arch-008/2026-11-16/resumed-validation/independent-review/resume-sql/test_real_role_path.py --junitxml=evidence/arch-008/2026-11-16/resumed-validation/independent-review/resume-real-sql.xml
