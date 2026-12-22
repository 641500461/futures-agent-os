"""Recheck original owner contracts, using one private peer-only cluster.

Run from the repository root. Never uses a configured database. The original
ten-contract test requires a Unix socket located directly in /tmp. No TCP,
provider or message transport is used. Only local reviewed rules are read.
"""

from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory

from sqlalchemy import create_engine, text

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())
GROUPS = (
    ("fao_arch004_shadow_ten_owner_runtime_20261209", "test_ten_market_owner_routing_postgresql", 10),
    ("fao_arch004_shadow_arch007_review_inputs", "test_arch_008_strategy_data_owner_postgresql", 4),
    ("fao_arch007_shadow_fao_arch004_shadow_review_inputs", "test_arch_007_owner_research_postgresql", 13),
    ("fao_arch004_shadow_planning_review_inputs", "test_arch_004_plan_owner_postgresql", 27),
)
RULES = ROOT / ".runtime/maint003/rules.json"
PIN = "a728bbfa4f5dbfa6ef69ff91eb8c649a5a5db1fd6a4f9456fd13d926099ba98a"


def execute(home):
    assert Path.cwd().samefile(ROOT)
    assert not RULES.is_symlink() and hashlib.sha256(RULES.read_bytes()).hexdigest() == PIN
    port = str(53000 + secrets.randbelow(10000))
    assert not Path("/tmp/.s.PGSQL." + port).exists()
    datadir = home / "pg"
    facts = home / "receipts"
    env = {
        k: v
        for k, v in os.environ.items()
        if k in {"LOGNAME", "HOME", "LANG", "LC_ALL", "PATH", "SHELL", "TMPDIR", "USER"}
    }
    env.update(
        PGHOST="/tmp",
        PGPORT=port,
        PYTHONPATH=os.pathsep.join(str(ROOT / x) for x in ("src", "tests/contract", "tests/integration", "scripts")),
    )

    def run(argv, **extra):
        p = subprocess.run(
            argv,
            env={**env, **extra},
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=300,
            text=True,
        )
        if p.returncode:
            for line in p.stdout.splitlines():
                if line.startswith(("FAILED ", "tests/", "E   ")) and "://" not in line:
                    print(line[:180])
            raise RuntimeError("Isolated step failed in " + Path(argv[0]).name)
        return p.stdout

    def verify(db):
        url = "postgresql+psycopg:///" + db + "?host=/tmp&port=" + port
        engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 3})
        try:
            with engine.connect() as c:
                current, path, listen, socket, active = c.execute(
                    text("""
                SELECT current_database(),current_setting('data_directory'),current_setting('listen_addresses'),
                current_setting('unix_socket_directories'),current_setting('port')
                """)
                ).one()
                assert current == db and Path(path).samefile(datadir)
                assert listen == "" and socket == "/tmp" and active == port
        finally:
            engine.dispose()
        return url

    run(
        [
            "initdb",
            "-D",
            datadir,
            "--no-sync",
            "--auth-local=peer",
            "--auth-host=reject",
            "--locale=C",
            "--encoding=UTF8",
        ]
    )
    try:
        run(
            [
                "pg_ctl",
                "-D",
                datadir,
                "-l",
                home / "server.log",
                "-o",
                f"-h '' -k /tmp -p {port} -c unix_socket_permissions=0700",
                "-w",
                "start",
            ]
        )
        for name, spec, count in GROUPS:
            verify("postgres")
            run(["createdb", "-h", "/tmp", "-p", port, name])
            scope = dict(FAO_DATABASE_URL=verify(name), TEN_OWNER_RULES=str(RULES), TEN_OWNER_EVIDENCE_DIR=str(facts))
            run([ROOT / ".venv/bin/alembic", "upgrade", "head"], **scope)
            assert verify(name) == scope["FAO_DATABASE_URL"]
            s = (
                run(
                    [
                        ROOT / ".venv/bin/python",
                        "-m",
                        "pytest",
                        "-q",
                        "-o",
                        "addopts=",
                        "--tb=short",
                        "-x",
                        "tests/integration/" + spec + ".py",
                    ],
                    **scope,
                )
                .strip()
                .splitlines()[-1]
            )
            print(json.dumps({"test": spec, "result": s}), flush=True)
            assert s.startswith(str(count) + " passed") and "skipped" not in s
        results = [json.loads(f.read_text()) for f in sorted(facts.glob("*.json"))]
        assert len(results) == len({v["instrument"] for v in results}) == 10
        for v in results:
            assert v["reviewed_rule_file_sha256"] == PIN and v["mode"] == "SYNTHETIC_ISOLATED_OWNER_ROUTING_ONLY"
            assert v["orders"] == v["fills"] == 2 and v["ledger_entries"] == 3
            assert v["final_flat"] and Decimal(v["cash_conservation_residual"]) == 0
            assert not v["real_order_routing"] and v["model_calls"] == 0
        print(
            json.dumps(
                {
                    "synthetic_instruments": sorted(v["instrument"] for v in results),
                    "flat": 10,
                    "orders": 20,
                    "fills": 20,
                    "ledger_entries": 30,
                    "zero_residual": 10,
                    "real_routes": 0,
                    "provider_calls": 0,
                }
            )
        )
    finally:
        if (datadir / "postmaster.pid").exists():
            run(["pg_ctl", "-D", datadir, "-m", "fast", "-w", "stop"])
        assert not (datadir / "postmaster.pid").exists()


if __name__ == "__main__":
    os.umask(0o077)
    with TemporaryDirectory(dir="/tmp", prefix="isolated-owners-") as tmp:
        execute(Path(tmp))
    print("Stopped and removed isolated owner cluster.")
