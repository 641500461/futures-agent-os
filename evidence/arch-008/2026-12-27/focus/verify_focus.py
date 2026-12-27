"""Reproduce ARCH-008 reports using only tracked inputs. Never start a market session or weekly job."""

from pathlib import Path
import os
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
PRIOR = HERE.parents[1] / "2026-12-23"
CHECKS = (
    ("source",),
    *(("walk", str(y)) for y in range(2023, 2027)),
    ("eval",),
    ("audit",),
    ("placebo",),
    ("sensitivity",),
    ("tables",),
    ("shared",),
    ("clock_source",),
    ("timing",),
    ("miss",),
    ("delivery",),
    ("overlap",),
    ("budget",),
    ("report",),
)


def verify():
    if not (ROOT / "pyproject.toml").is_file() or len(list((HERE / "receipts").glob("*.json.gz"))) != 18:
        raise ValueError("MISSING_HISTORY")
    clean = {k: os.environ[k] for k in ("PATH", "TMPDIR", "LANG", "LC_ALL") if k in os.environ}
    clean.update(PYTHONPATH=str(ROOT / "src"), TZ="Asia/Shanghai", PYTHONDONTWRITEBYTECODE="1", PYTHON_CPU_COUNT="1")
    for k in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "MKL_NUM_THREADS",
        "RAYON_NUM_THREADS",
    ):
        clean[k] = "1"

    def run(*args):
        print("checking", " ".join(Path(a).name for a in args[1:]), flush=True)
        subprocess.run(args, cwd=ROOT, env=clean, stdin=subprocess.DEVNULL, check=True)

    for name, *args in CHECKS:
        run(sys.executable, "-B", str(HERE / ("focus_" + name + ".py")), *args, "--check")
    run("node", str(HERE / "check-focus.mjs"))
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
        str(HERE),
        str(HERE.parents[1] / "2026-12-24" / "spread"),
        str(HERE.parents[1] / "2026-12-24" / "medium"),
        str(PRIOR / "session-study"),
        str(PRIOR / "specialized"),
        str(ROOT / "tests/contract/test_weekly_maintenance.py"),
    )
    print("ARCH-008 FOCUS OFFLINE OK", flush=True)


if __name__ == "__main__":
    verify()
