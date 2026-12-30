"""Verify all derived data and pages from a clean local copy without SDK downloads, scheduling or changing files."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parents[3]
STEPS = (
    "protect_eval",
    "protect_diagnostics",
    "protect_missed",
    "protect_tables",
    "protect_report",
    "protect_cross",
    "protect_cross --explain",
    "protect_dependence",
    "protect_lag",
    "protect_contributions",
    "protect_explain",
    "protect_cross_tables",
    "protect_cross_report",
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
    for step in STEPS:
        script, *flags = step.split()
        subprocess.run(
            [sys.executable, "-B", str(ROOT / (script + ".py")), *flags, "--check"], env=env, cwd=PROJECT, check=True
        )
    subprocess.run(["node", str(ROOT / "check-protect.mjs")], cwd=PROJECT, env=env, check=True)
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
    print(
        "Five markets, archived signals, both calendar starts, shared ledgers, diagnostics and seven offline pages verified."
    )


if __name__ == "__main__":
    run()
