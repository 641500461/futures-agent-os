"""Re-create the study offline. No live cursor, credentials, SDK connection or trading engine."""

from __future__ import annotations
from pathlib import Path
import os
import sys
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
CHECKS = (
    ("session_audit",),
    *(("session_learning", str(y)) for y in range(2023, 2027)),
    ("session_eval",),
    ("session_confirmation",),
    ("session_exports",),
    ("session_attribution",),
    ("session_joint",),
    ("session_carry",),
    ("session_report",),
    ("watch_history",),
    ("watch_capacity",),
    ("verify_capacity",),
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

    def run(*args):
        print("checking", " ".join(Path(v).name for v in args[1:]), flush=True)
        subprocess.run(args, cwd=ROOT, stdin=subprocess.DEVNULL, env=env, check=True)

    for source, *args in CHECKS:
        run(sys.executable, "-B", str(HERE / (source + ".py")), *args, "--check")
    run(sys.executable, "-B", str(HERE / "verify_csv.py"))
    run("node", str(HERE / "check-report.mjs"))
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
        str(HERE.parent / "specialized"),
        str(ROOT / "tests/contract/test_weekly_maintenance.py"),
    )
    print("OFFLINE VERIFICATION OK", flush=True)


if __name__ == "__main__":
    verify()
