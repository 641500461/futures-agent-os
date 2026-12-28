"""Rebuild from closed derived records only. No weekly maintenance, remote market data or agent calls."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
BASE = HERE.parents[1]
STEPS = (
    ("source",),
    *(("walk", str(y)) for y in range(2023, 2027)),
    ("eval",),
    ("breadth",),
    ("audit",),
    ("diagnostics",),
    ("universe",),
    ("exports",),
    ("application",),
    ("capacity",),
    ("thinning",),
    ("report",),
)
SUITES = (
    HERE,
    BASE / "2026-12-27/focus",
    BASE / "2026-12-24/spread",
    BASE / "2026-12-24/medium",
    BASE / "2026-12-23/session-study",
    BASE / "2026-12-23/specialized",
    ROOT / "tests/contract/test_weekly_maintenance.py",
)


def verify():
    if not (ROOT / "pyproject.toml").is_file() or len(list((HERE / "receipts").glob("*.json.gz"))) != 48:
        raise ValueError("MISSING_SEGMENTS")
    env = {k: v for k, v in os.environ.items() if k in ("LANG", "LC_ALL", "PATH", "TMPDIR")}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(ROOT / "src"), TZ="Asia/Shanghai", PYTHON_CPU_COUNT="1")
    for label in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "RAYON_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        env[label] = "1"

    def run(*args):
        print("checking", *(Path(a).name for a in args[1:]), flush=True)
        subprocess.run(args, check=True, stdin=subprocess.DEVNULL, cwd=ROOT, env=env)

    for step, *params in STEPS:
        run(sys.executable, "-B", HERE / f"rotation_{step}.py", *params, "--check")
    run("node", HERE / "check-rotation.mjs")
    run(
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
        *SUITES,
    )
    print("ARCH-008 ROTATION OFFLINE OK", flush=True)


if __name__ == "__main__":
    verify()
