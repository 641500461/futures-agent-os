#!/bin/sh
# Run from /Users/qiu/work/futures-agent-os; candidate fixture links recorded in isolation-and-identity.json.
set -eu
candidate=.runtime/arch008-resume-deadline-candidate
export PYTHONPATH="$candidate/src"
.venv/bin/python -c 'import futures_agent_os.adapters.codex_app_server as m; print(m.__file__)'
.venv/bin/python -m pytest "$candidate/tests/contract" "$candidate/tests/unit" "$candidate/tests/property"
.venv/bin/ruff check "$candidate/src" "$candidate/tests/contract/test_arch008_local_provider_deadline.py" "$candidate/tests/contract/test_arch_002_shadow.py"
.venv/bin/ruff format --check "$candidate/src" "$candidate/tests/contract/test_arch008_local_provider_deadline.py" "$candidate/tests/contract/test_arch_002_shadow.py"
MYPYPATH="$candidate/src" .venv/bin/mypy --no-incremental --follow-imports=silent --config-file pyproject.toml "$candidate/src/futures_agent_os/adapters/codex_app_server.py" "$candidate/src/futures_agent_os/agent_orchestration/arch_experts.py"
# Full-source comparison (both presently exit 1 with the same two existing JsonValue errors):
# MYPYPATH=src .venv/bin/mypy --no-incremental --config-file pyproject.toml src
# MYPYPATH="$candidate/src" .venv/bin/mypy --no-incremental --config-file pyproject.toml "$candidate/src"
