"""Verify all derived data and pages from a clean local copy without SDK downloads, scheduling or changing files."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parents[3]
STEPS = (
    "five_train",
    "five_eval",
    "five_diagnostics",
    "five_common",
    "five_tables",
    "five_fragility",
    "five_slots",
    "five_directions",
    "five_report",
)


def run():
    env = dict(
        os.environ,
        PYTHONPATH=str(PROJECT / "src"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHON_CPU_COUNT="1",
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        VECLIB_MAXIMUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
    )
    for script in STEPS:
        subprocess.run(
            [sys.executable, "-B", str(ROOT / (script + ".py")), "--check"], env=env, cwd=PROJECT, check=True
        )
    subprocess.run(["node", str(ROOT / "check-five.mjs")], cwd=PROJECT, env=env, check=True)
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-q",
            "-x",
            "--tb=short",
            str(ROOT),
        ],
        env=env,
        cwd=PROJECT,
        check=True,
    )
    print("Five-market receipts, frozen decisions, daily balances, diagnostics and six offline reports verified.")


if __name__ == "__main__":
    run()
