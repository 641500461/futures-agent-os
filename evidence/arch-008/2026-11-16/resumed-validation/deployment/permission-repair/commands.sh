#!/bin/sh
# Run from repository root. Creates only this disposable database, refuses existing.
set -eu
createdb -h /tmp -U qiu fao_arch004_shadow_arch008_deploy_20261116034300
trap 'dropdb -h /tmp -U qiu fao_arch004_shadow_arch008_deploy_20261116034300' 0
ARCH008_DEPLOYMENT_TEST_DB_URL='postgresql+psycopg://qiu@/fao_arch004_shadow_arch008_deploy_20261116034300?host=/tmp'
export ARCH008_DEPLOYMENT_TEST_DB_URL
FAO_DATABASE_URL="$ARCH008_DEPLOYMENT_TEST_DB_URL" .venv/bin/alembic upgrade head
.venv/bin/python -m pytest evidence/arch-008/2026-11-16/resumed-validation/deployment/permission-repair/test_deployment_owner_permissions.py
.venv/bin/ruff check evidence/arch-008/2026-11-16/resumed-validation/deployment/controlled_install.py evidence/arch-008/2026-11-16/resumed-validation/deployment/permission-repair/test_deployment_owner_permissions.py
