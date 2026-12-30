"""Verify all derived data and pages from a clean local copy without SDK downloads, scheduling or changing files."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parents[3]
STEPS = ("transfer_eval", "transfer_audit", "transfer_windows", "transfer_misses", "transfer_calendar")
MECHANISMS = ("transfer_mixed",)
CHALLENGES = ("transfer_influence", "transfer_precision")
REPORTS = ("transfer_tables", "transfer_report", "transfer_compare")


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
    cli = argparse.ArgumentParser()
    cli.add_argument("--stage", choices=("all", "numeric", "mechanisms", "challenges", "reports"), default="all")
    stage = cli.parse_args().stage
    source = STEPS if stage in ("all", "numeric") else ()
    source += MECHANISMS if stage in ("all", "mechanisms") else ()
    source += CHALLENGES if stage in ("all", "challenges") else ()
    pages = REPORTS if stage in ("all", "reports") else ()
    for step in source + pages:
        print("Rebuilding", step, flush=True)
        script, *flags = step.split()
        subprocess.run(
            [sys.executable, "-B", str(ROOT / (script + ".py")), *flags, "--check"], env=env, cwd=PROJECT, check=True
        )
    if not pages:
        print("Verified stage", stage)
        return
    subprocess.run(["node", str(ROOT / "check-transfer.mjs")], cwd=PROJECT, env=env, check=True)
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
    print("Validated requested stages for the five-market research panel and seven offline pages.")


if __name__ == "__main__":
    run()
