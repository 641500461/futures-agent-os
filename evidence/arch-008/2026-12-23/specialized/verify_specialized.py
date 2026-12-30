"""Offline, single-process-at-a-time replay from versioned, derived records. No weekly cursor or SDK requests."""

from __future__ import annotations
import argparse
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
PRIMARY = (
    *(("annual_lock", str(year)) for year in range(2023, 2027)),
    ("missing_months",),
    ("specialized_eval",),
    ("weekly_distribution",),
    ("primary_summary",),
    ("rehearsal",),
    ("week_replay",),
    ("shared_capital",),
    ("direction_review",),
    ("analog_lock",),
)
SECONDARY = tuple(
    (s,)
    for s in (
        "subbar_compare",
        "entry_diagnostics",
        "conditional",
        "retry_analysis",
        "analog_review",
        "reserve_review",
        "audit_prices",
        "execution_diff",
        "loss_review",
        "specialized_tables",
        "specialized_report",
    )
)


def run(command, env):
    print("checking", *[Path(arg).name for arg in command[1:]], flush=True)
    subprocess.run(command, cwd=ROOT, env=env, check=True, stdin=subprocess.DEVNULL)


def verify(primary_only=False):
    env = {k: os.environ[k] for k in ("PATH", "TMPDIR", "LANG", "LC_ALL") if k in os.environ}
    env.update(PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1", TZ="Asia/Shanghai", PYTHON_CPU_COUNT="1")
    for k in (
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        env[k] = "1"
    if not (HERE / "collection.json").is_file() or not (ROOT / "pyproject.toml").is_file():
        raise ValueError("SOURCE_LAYOUT")
    for name, *rest in PRIMARY if primary_only else PRIMARY + SECONDARY:
        run([sys.executable, "-B", str(HERE / (name + ".py")), *rest, "--check"], env)
    if not primary_only:
        run([sys.executable, "-B", str(HERE / "verify_exports.py")], env)
        run(["node", str(HERE / "check-specialized.mjs")], env)
    run(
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
            str(HERE),
        ],
        env,
    )
    print("PRIMARY OK" if primary_only else "OFFLINE VERIFICATION OK", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--primary-only", action="store_true", help="Run just the 15-minute historical study and tests."
    )
    verify(parser.parse_args().primary_only)
