#!/bin/sh
set -eu
root="$(git rev-parse --show-toplevel)"
cd "$root"
d="$root/evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/resume-current-sources"
c="$root/.runtime/arch008-ram-pair-candidate"
db="fao_arch004_shadow_pair_$$"
tmp="$(mktemp -d /tmp/q4-XXXXXX)"
createdb -h /tmp -U qiu "$db"
trap 'dropdb -h /tmp -U qiu "$db"; rm -rf "$tmp"' EXIT
export RAM_PAIR_TEST_DB="postgresql+psycopg://qiu@/$db?host=/tmp"
FAO_DATABASE_URL="$RAM_PAIR_TEST_DB" .venv/bin/alembic upgrade head
export PYTHONPATH="$c/src:$c/tests/contract"
.venv/bin/python -m pytest --basetemp="$tmp" "$d/test_resume.py" "$@"
