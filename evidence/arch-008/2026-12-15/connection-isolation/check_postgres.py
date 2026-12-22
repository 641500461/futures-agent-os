"""Reproduce connection-isolation checks using a fresh peer-only local cluster.

Run with the repository's Python from the repository root. No external API,
production database, production queue or credentials are used.
"""

from __future__ import annotations
from pathlib import Path
import argparse
import json
import os
import secrets
import subprocess
import tempfile
from sqlalchemy import create_engine, text


HERE = Path(__file__).resolve().parent
ROOT = next(d for d in HERE.parents if (d / "pyproject.toml").is_file())
SPECS = {
    "disconnect": (
        "fao_arch003_shadow_connectivity",
        ["test_arch_003_shadow_postgresql", str(HERE / "reconnection_pg.py")],
    ),
    "review": (
        "fao_arch007_arch004_shadow_isolated_review",
        [
            "test_arch008_review_budget_postgresql",
            "test_arch_007_full_phase_postgresql",
            "test_lh_trigger_full_plan_postgresql",
            "test_ten_simulation_full_phase_postgresql",
        ],
    ),
    "events": (
        "fao_arch007_shadow_fao_arch004_shadow_isolated",
        ["test_arch_007_producer_postgresql", "test_arch_007_scheduler_events_postgresql"],
    ),
    "learning": ("fao_arch005_shadow_fao_arch004_shadow_isolated", ["test_arch_008_current_learning_postgresql"]),
    "clockpair": ("fao_arch007_shadow_fao_arch004_shadow_clockpair", [str(HERE / "trading_date_pg.py")]),
}


def run(root, groups):
    assert root.is_dir() and (root / "alembic.ini").exists()
    base = root.resolve()
    port = str(53000 + secrets.randbelow(10000))
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="fao-private-", dir="/tmp") as tmp:
        directory = Path(tmp) / "cluster"
        env = {
            k: v
            for k, v in os.environ.items()
            if k in {"HOME", "PATH", "LANG", "LC_ALL", "USER", "LOGNAME", "TMPDIR", "SHELL"}
        }
        env.update(
            PYTHONPATH=os.pathsep.join(
                str(base / q) for q in ("src", "tests/contract", "tests/integration", "scripts")
            ),
            PGHOST=tmp,
            PGPORT=port,
            TEMPORARY_CLUSTER_DIRECTORY=str(directory),
        )

        def command(args, extra=None):
            return subprocess.run(
                args,
                env={**env, **(extra or {})},
                cwd=base,
                timeout=300,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )

        def ok(args, extra=None):
            result = command(args, extra)
            if result.returncode != 0:
                raise RuntimeError("Local setup failed: " + Path(args[0]).name)

        def verify(uri, name):
            engine = create_engine(uri, hide_parameters=True, connect_args={"connect_timeout": 3})
            try:
                with engine.connect() as c:
                    db, actual, p, listen = c.execute(
                        text(
                            "SELECT current_database(),current_setting('data_directory'),current_setting('port'),current_setting('listen_addresses')"
                        )
                    ).one()
                    assert db == name and Path(actual).samefile(directory) and p == port and listen == ""
            finally:
                engine.dispose()

        bindir = ROOT / ".venv/bin"
        ok(
            [
                "initdb",
                "-D",
                directory,
                "--no-sync",
                "--auth-local=peer",
                "--auth-host=reject",
                "--locale=C",
                "--encoding=UTF8",
            ]
        )

        def url(name):
            return f"postgresql+psycopg:///{name}?host={tmp}&port={port}"

        failed = []
        try:
            ok(
                [
                    "pg_ctl",
                    "-D",
                    directory,
                    "-l",
                    Path(tmp) / "postgres.log",
                    "-o",
                    f"-h '' -k {tmp} -p {port} -c unix_socket_permissions=0700",
                    "-w",
                    "start",
                ]
            )
            verify(url("postgres"), "postgres")
            for label in groups:
                name, cases = SPECS[label]
                ok(["createdb", "-h", tmp, "-p", port, name])
                verify(url(name), name)
                setting = {"FAO_DATABASE_URL": url(name)}
                ok([bindir / "alembic", "upgrade", "head"], setting)
                files = [q if q.endswith(".py") else f"tests/integration/{q}.py" for q in cases]
                res = command(
                    [bindir / "python", "-m", "pytest", "-q", "-o", "addopts=", "--tb=short", "-x", *files], setting
                )
                tail = res.stdout.strip().splitlines()
                assert tail
                print(json.dumps(dict(group=label, result=tail[-1], exit_code=res.returncode)), flush=True)
                if res.returncode or "skipped" in tail[-1] or "passed" not in tail[-1]:
                    failed.append(label)
                    # Synthetic fixture failures only. Never dump environment settings.
                    for line in tail:
                        if line.startswith(("E   ", "FAILED ", "tests/", "evidence/")) and "://" not in line:
                            print(line[:175])
        finally:
            if (directory / "postmaster.pid").exists():
                ok(["pg_ctl", "-D", directory, "-m", "fast", "-w", "stop"])
            assert not (directory / "postmaster.pid").exists()
        if failed:
            raise RuntimeError("Isolated test failure: " + ", ".join(failed))
    print("Isolated peer-only cluster shut down and removed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--staged", action="store_true")
    parser.add_argument("--group", choices=list(SPECS))
    args = parser.parse_args()
    run(
        ROOT / ".runtime/arch008-20261215-disconnect/trial" if args.staged else ROOT,
        [args.group] if args.group else list(SPECS),
    )
