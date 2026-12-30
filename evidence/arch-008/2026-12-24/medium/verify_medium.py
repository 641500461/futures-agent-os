"""Isolated offline replay. No provider credentials, order path or local weekly cursor."""

from __future__ import annotations
from pathlib import Path
import os
import sys
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
PRIOR = HERE.parents[1] / "2026-12-23"
CHECKS = (
    ("medium_audit",),
    *(("medium_choose", str(y)) for y in range(2023, 2027)),
    ("medium_eval",),
    ("medium_pairs",),
    ("medium_watch",),
    ("medium_exports",),
    ("medium_contrasts",),
    ("medium_overview",),
    ("medium_overlap",),
    ("medium_pp",),
    ("medium_protection",),
    ("medium_report",),
)


def verify():
    env = {k: os.environ[k] for k in ("PATH", "TMPDIR", "LANG", "LC_ALL") if k in os.environ}
    env.update(PYTHONPATH=str(ROOT / "src"), TZ="Asia/Shanghai", PYTHONDONTWRITEBYTECODE="1", PYTHON_CPU_COUNT="1")
    for k in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        env[k] = "1"
    if not (ROOT / "pyproject.toml").is_file() or not (HERE / "collection.json").is_file():
        raise ValueError("LAYOUT")
    if not all((HERE / "receipts" / f"{year}.json.gz").is_file() for year in range(2021, 2027)):
        raise ValueError("SOURCE_MISSING")

    def run(*args):
        print("checking", " ".join(Path(v).name for v in args[1:]), flush=True)
        subprocess.run(args, cwd=ROOT, stdin=subprocess.DEVNULL, env=env, check=True)

    for source, *args in CHECKS:
        run(sys.executable, "-B", str(HERE / (source + ".py")), *args, "--check")
    run(sys.executable, "-B", str(HERE / "verify_medium_tables.py"))
    run("node", str(HERE / "check-medium.mjs"))
    run(
        sys.executable,
        "-B",
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-o",
        "addopts=",
        "-x",
        "-q",
        "--tb=short",
        str(HERE),
        str(PRIOR / "session-study"),
        str(PRIOR / "specialized"),
        str(ROOT / "tests/contract/test_weekly_maintenance.py"),
    )
    print("OFFLINE VERIFICATION OK", flush=True)


if __name__ == "__main__":
    verify()
