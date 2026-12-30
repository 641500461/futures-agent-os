"""Run every integration module on disposable PostgreSQL, respecting suite-specific database guards."""

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url


def group(name):
    if name.startswith("arch008_standing"):
        return "fao_arch004_shadow_standing"
    if name.startswith("arch_004") or name.startswith("maint004_main_owner"):
        return "fao_arch004_shadow"
    if name.startswith("arch_005") or name.startswith("maint004_canonical"):
        return "fao_arch005_shadow"
    if name.startswith("arch_007"):
        return "fao_arch007_shadow"
    if name.startswith("arch_008_source_replacement"):
        return "fao_arch008_replacement"
    if name.startswith("grok_006_daily_limits"):
        return "fao_grok006_dynamic_test"
    if name.startswith("grok_007_operations"):
        return "fao_ci_operations"
    return "fao_ci_default"


def main():
    url = make_url(os.environ["FAO_DATABASE_URL"])
    if (
        url.database != "futures_agent_os"
        or url.host != "127.0.0.1"
        or url.port != 54329
        or url.query
        or os.environ.get("GITHUB_ACTIONS") != "true"
    ):
        raise RuntimeError("Only the disposable CI service is supported")
    groups = {}
    for path in sorted(Path("tests/integration").rglob("test_*.py")):
        groups.setdefault(group(path.stem.removeprefix("test_")), []).append(str(path))
    suffix = uuid4().hex[:12]
    template = "fao_ci_template_" + suffix

    def run(db, *args):
        return subprocess.run(
            [sys.executable, "-m", *args],
            env={**os.environ, "FAO_DATABASE_URL": url.set(database=db).render_as_string(hide_password=False)},
        )

    with psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False), autocommit=True
    ) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(template)))
        try:
            run(template, "alembic", "upgrade", "head").check_returncode()
            failures = []
            for key, paths in groups.items():
                db = key + "_" + suffix
                print(key, len(paths), flush=True)
                conn.execute(
                    sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(db), sql.Identifier(template))
                )
                try:
                    if run(db, "pytest", "--tb=short", *paths).returncode:
                        failures.append(key)
                finally:
                    conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(db)))
            if failures:
                raise SystemExit(f"Failed groups {failures}")
        finally:
            conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(template)))


if __name__ == "__main__":
    main()
