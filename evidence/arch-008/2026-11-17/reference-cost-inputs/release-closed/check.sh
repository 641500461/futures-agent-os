#!/bin/sh
set -eu
root="$(git rev-parse --show-toplevel)"
cd "$root"
d="$root/evidence/arch-008/2026-11-17/reference-cost-inputs/release-closed"
db="fao_arch004_shadow_pair_reference_closed_$$"
tmp="$(mktemp -d /tmp/ref-release-XXXXXX)"
createdb -h /tmp -U qiu "$db"
cleanup() {
    result=$?
    if [ "$result" -ne 0 ]; then
        find "$tmp" -path '*/reference-execution/installed-tests.log' -exec tail -70 {} \;
        find "$tmp" -path '*/reference-execution/migration.log' -exec tail -30 {} \;
    fi
    dropdb -h /tmp -U qiu "$db"
    rm -rf "$tmp"
}
trap cleanup EXIT
export RAM_PAIR_TEST_DB="postgresql+psycopg://qiu@/$db?host=/tmp"
FAO_DATABASE_URL="$RAM_PAIR_TEST_DB" .venv/bin/alembic upgrade 0036_arch_008_research_refresh
export PYTHONPATH="$root/src:$root/tests/contract"
.venv/bin/python -m pytest --basetemp="$tmp" "$d/test_closed.py" "$@"
