"""One offline verification entry point, no database, SDK session, model or order endpoint."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def main():
    for threads in (
        "OPENBLAS_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "OMP_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "MKL_NUM_THREADS",
    ):
        os.environ[threads] = "1"
    tasks = [
        ["screening.py", "verify"],
        ["control.py", "verify"],
        ["reconcile.py", "--check"],
        ["audit_report.py", "--check"],
        ["reporting.py", "--check"],
    ]
    for filename, *options in tasks:
        subprocess.run([sys.executable, "-B", str(HERE / filename), *options], check=True)
    node = shutil.which("node")
    if node:
        subprocess.run([node, str(HERE / "check-report.mjs")], check=True)
    else:
        print("No Node runtime, skipped optional browser-script test")
    print("Verified offline cash projections, decisions and reports.")


if __name__ == "__main__":
    main()
