#!/bin/sh
set -eu
root="$(git rev-parse --show-toplevel)"
dir="$root/evidence/arch-008/2026-11-16/resumed-validation/deployment/startup-current-identity"
scratch="$(mktemp -d "$root/.runtime/arch008-identity-rehearsal-XXXXXX")"
trap 'rm -rf "$scratch"' EXIT
cp -R -P "$root/.runtime/arch008-resume-deadline-candidate/." "$scratch/"
cp "$dir/candidate/pilot_startup_registry.py" "$scratch/src/futures_agent_os/adapters/"
cp "$dir/candidate/test_arch008_pilot_startup_registry.py" "$scratch/tests/contract/"
export PYTHONPATH="$scratch/src"
"$root/.venv/bin/python" -m pytest "$scratch/tests/contract" "$scratch/tests/unit" "$scratch/tests/property" --junitxml="$dir/full-tests.xml"
