#!/bin/sh
set -eu
cd /Users/qiu/work/futures-agent-os
phase_review_db="fao_arch004_shadow_strategy_phase_review_$$"
createdb -h /tmp -U qiu "$phase_review_db"
trap 'dropdb -h /tmp -U qiu "$phase_review_db"' EXIT
export ARCH008_PHASE_SQL_URL="postgresql+psycopg://qiu@/$phase_review_db?host=/tmp"
FAO_DATABASE_URL="$ARCH008_PHASE_SQL_URL" .venv/bin/alembic upgrade head
export PYTHONPATH=.runtime/arch008-strategy-phase-candidate/src:evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/release
.venv/bin/python -m pytest -q evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/release/test_release_sql.py::test_complete_controller_lifecycle_typed_mode3_to4_g5_g6_g7_and_resume evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/release/test_release_sql.py::test_same_session_readiness_wait_missing_stale_health_then_fresh_resume --junitxml=evidence/arch-008/2026-11-16/resumed-validation/independent-review/strategy7-release-sql.xml
