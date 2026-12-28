"""Reproduce every derived table from this repository's tracked files, without writing."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

FOLDER = Path(__file__).resolve().parent
PROJECT = FOLDER.parents[3]


def run():
    env = dict(
        os.environ,
        PYTHONPATH=str(PROJECT / "src"),
        PYTHONDONTWRITEBYTECODE="1",
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        VECLIB_MAXIMUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
        PYTHON_CPU_COUNT="1",
    )
    for command in (
        ("shortlist_history", "--train"),
        ("shortlist_history",),
        ("shortlist_controls",),
        ("shortlist_tables",),
        ("shortlist_focus",),
        ("shortlist_overlap",),
    ):
        name, *flags = command
        subprocess.run(
            [sys.executable, "-B", str(FOLDER / (name + ".py")), *flags, "--check"], env=env, cwd=PROJECT, check=True
        )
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
            str(FOLDER),
        ],
        env=env,
        cwd=PROJECT,
        check=True,
    )
    print("Shortlist and diagnostic checks complete.")


if __name__ == "__main__":
    run()
