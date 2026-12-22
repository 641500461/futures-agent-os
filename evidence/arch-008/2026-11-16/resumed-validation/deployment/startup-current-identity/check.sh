#!/bin/sh
set -eu
cd "$(git rev-parse --show-toplevel)"
dir=evidence/arch-008/2026-11-16/resumed-validation/deployment/startup-current-identity
db="fao_arch004_shadow_arch008_identity_$$"
createdb -h /tmp -U qiu "$db"
trap 'dropdb -h /tmp -U qiu "$db"' EXIT
export ARCH008_DEPLOYMENT_TEST_DB_URL="postgresql+psycopg://qiu@/$db?host=/tmp"
FAO_DATABASE_URL="$ARCH008_DEPLOYMENT_TEST_DB_URL" .venv/bin/alembic upgrade head
.venv/bin/python -m pytest "$dir/test_identity_install.py" "$@"
