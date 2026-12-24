"""Complete isolated, offline verification with no local quote, account or weekly state."""

from __future__ import annotations

from pathlib import Path
import os
import sys
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
PRIOR = HERE.parents[1] / "2026-12-23"
CHECKS = (
    ("pp_audit",),
    ("spread_pp_compare",),
    ("spread_collect",),
    ("spread_audit",),
    *(("spread_training", str(y)) for y in range(2023, 2027)),
    ("spread_eval",),
    ("spread_increments",),
    ("spread_stability",),
    ("spread_allocation",),
    ("spread_controls",),
    ("spread_medium",),
    ("spread_confirmation",),
    ("spread_switches",),
    ("spread_overlap",),
    ("spread_exports",),
    ("spread_report",),
)


def verify():
    env = {k: os.environ[k] for k in ("PATH", "TMPDIR", "LANG", "LC_ALL") if k in os.environ}
    env.update(PYTHONPATH=str(ROOT / "src"), TZ="Asia/Shanghai", PYTHONDONTWRITEBYTECODE="1", PYTHON_CPU_COUNT="1")
    for k in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "MKL_NUM_THREADS",
        "RAYON_NUM_THREADS",
    ):
        env[k] = "1"
    if not (ROOT / "pyproject.toml").is_file() or not (HERE / "collection.json").is_file():
        raise ValueError("LAYOUT")
    if not all((HERE / "receipts" / f"{k:02}.json.gz").is_file() for k in range(24)):
        raise ValueError("WINDOWS")

    def run(*args):
        print("checking", " ".join(Path(v).name for v in args[1:]), flush=True)
        subprocess.run(args, cwd=ROOT, stdin=subprocess.DEVNULL, env=env, check=True)

    for source, *args in CHECKS:
        run(sys.executable, "-B", str(HERE / (source + ".py")), *args, "--check")
    run(sys.executable, "-B", str(HERE / "verify_spread_tables.py"))
    run(sys.executable, "-B", str(HERE / "verify_spread_supplement.py"))
    run("node", str(HERE / "check-spread.mjs"))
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
        str(HERE.parent / "medium"),
        str(PRIOR / "session-study"),
        str(PRIOR / "specialized"),
        str(ROOT / "tests/contract/test_weekly_maintenance.py"),
    )
    print("OFFLINE VERIFICATION OK", flush=True)


if __name__ == "__main__":
    verify()
