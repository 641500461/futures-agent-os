"""Reproduce committed evidence from derived observations, offline. No SDK session, orders or schedule changes."""

from __future__ import annotations
from pathlib import Path
import argparse
import os
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
STAGES = {
    "numeric": ("collect", "select", "eval"),
    "comparisons": ("compare", "audit", "funnel", "tail", "copper", "cross", "delivery"),
    "execution": ("open_source", "slippage"),
    "years": ("annual",),
    "windows": ("windows", "blocks", "stability"),
    "reports": ("output",),
}


def verify(stage):
    env = dict(os.environ)
    for key in (
        "PYTHON_CPU_COUNT",
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "RAYON_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "PYTHONDONTWRITEBYTECODE",
    ):
        env[key] = "1"
    env["PYTHONPATH"] = str(ROOT / "src")

    def run(*cmd):
        subprocess.run(list(map(str, cmd)), check=True, cwd=ROOT, env=env, stdin=subprocess.DEVNULL)

    for key, steps in STAGES.items():
        if key != stage and stage != "all":
            continue
        for name in steps:
            print("Verifying", name, flush=True)
            module = "windows" if name == "annual" else name
            flag = "--check" if name in ("collect", "open_source") else "--verify"
            extra = ("--annual",) if name == "annual" else ()
            run(sys.executable, "-B", HERE / ("hp_" + module + ".py"), flag, *extra)
        if key == "reports":
            run("node", HERE / "check-protection.mjs")
            run(
                sys.executable,
                "-B",
                "-m",
                "pytest",
                "-q",
                "-o",
                "addopts=",
                "-p",
                "no:cacheprovider",
                "--tb=short",
                HERE,
            )
        print("Verified", key, flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--stage", choices=(*STAGES, "all"), default="all")
    verify(cli.parse_args().stage)
