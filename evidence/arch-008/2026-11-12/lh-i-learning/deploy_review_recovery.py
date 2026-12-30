"""Controlled flat-account restart of only the existing LH/I pilot launchd unit."""

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import time
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text

ROOT = Path("/Users/qiu/work/futures-agent-os")
OUTPUT = Path(__file__).resolve().parent
LABEL = "com.qiu.futures-agent-os.event-quote-pilot"
PLIST = Path("/Users/qiu/Library/LaunchAgents") / (LABEL + ".plist")
CONFIG = ROOT / ".runtime/maint004/installed.json"
TARGET = f"gui/{os.getuid()}/{LABEL}"


def run(*args):
    return subprocess.run(args, text=True, capture_output=True, timeout=30)


def pid():
    result = run("launchctl", "print", TARGET)
    match = re.search(r"^\s*pid = (\d+)\s*$", result.stdout, re.M)
    return int(match.group(1)) if match else None


def facts():
    engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp")
    result = {}
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            for table in (
                "grok_simulation_account",
                "grok_simulation_order",
                "grok_simulation_fill",
                "grok_simulation_ledger",
                "grok_simulation_lot",
                "arch_trade_intent",
                "arch_producer_binding",
            ):
                rows = sorted(
                    json.dumps(dict(row), sort_keys=True, default=str)
                    for row in connection.execute(text(f"SELECT * FROM fao.{table}")).mappings()
                )
                result[table] = {"rows": len(rows), "sha256": hashlib.sha256(json.dumps(rows).encode()).hexdigest()}
            result["working_orders"] = connection.execute(
                text("SELECT count(*) FROM fao.grok_simulation_order WHERE status IN ('WORKING','PARTIALLY_FILLED')")
            ).scalar_one()
            result["control"] = [
                dict(row)
                for row in connection.execute(
                    text("SELECT paused,request_id FROM fao.grok_operator_control")
                ).mappings()
            ]
            transaction.rollback()
    finally:
        engine.dispose()
    return result


def main():
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    if not 0 <= now.hour < 8:
        raise RuntimeError("this dated procedure is restricted to the verified closed overnight source period")
    manifest = plistlib.loads(PLIST.read_bytes())
    expected = [
        str(ROOT / ".venv/bin/python"),
        "-u",
        str(ROOT / "scripts/run_live_event_pilot.py"),
        "--main-config",
        str(CONFIG),
    ]
    if manifest["Label"] != LABEL or manifest["ProgramArguments"] != expected:
        raise RuntimeError("pilot service binding differs")
    config = json.loads(CONFIG.read_text())
    if (
        config["decision_scope"] != "main-lh-i-simulation"
        or config["real_routing_enabled"] is not False
        or set(config["instruments"]) != {"DCE.LH2701", "DCE.I2701"}
    ):
        raise RuntimeError("scope differs")
    before = facts()
    if before["grok_simulation_lot"]["rows"] or before["working_orders"]:
        raise RuntimeError("flat account and zero working orders required")
    old_pid = pid()
    if old_pid is None:
        raise RuntimeError("existing pilot PID not observed")
    config_sha = hashlib.sha256(CONFIG.read_bytes()).hexdigest()
    log = Path(manifest["StandardOutPath"])
    offset = log.stat().st_size
    result = {
        "started_at": now.isoformat(),
        "scope": config["decision_scope"],
        "old_pid": old_pid,
        "config_sha256": config_sha,
        "before": before,
    }
    (OUTPUT / "deployment.json").write_text(json.dumps(result, default=str, indent=2) + "\n")
    stop = run("launchctl", "bootout", f"gui/{os.getuid()}", str(PLIST))
    if stop.returncode:
        raise RuntimeError("launchd bootout failed: " + stop.stderr[:200])
    for _ in range(30):
        alive = run("ps", "-p", str(old_pid), "-o", "pid=")
        if alive.returncode != 0:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("old pilot PID did not exit; do not bootstrap concurrently")
    result["old_pid_exit_verified"] = True
    start = run("launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST))
    if start.returncode:
        raise RuntimeError("launchd bootstrap failed: " + start.stderr[:200])
    new_pid = None
    for _ in range(30):
        new_pid = pid()
        if new_pid is not None and new_pid != old_pid:
            break
        time.sleep(0.5)
    if new_pid is None or new_pid == old_pid:
        raise RuntimeError("new pilot PID not observed")
    if hashlib.sha256(CONFIG.read_bytes()).hexdigest() != config_sha:
        raise RuntimeError("installed config changed during deployment")
    after = facts()
    if after != before:
        raise RuntimeError("business/producer/control facts changed; inspect before further action")
    result.update(
        new_pid=new_pid,
        after=after,
        business_and_producer_unchanged=True,
        output_log_offset=offset,
        completed_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        execution_readiness="PENDING_NEXT_FRESH_LH_I_SESSION",
        boundary="RESEARCH_AND_LOCAL_SIMULATION_ONLY",
    )
    (OUTPUT / "deployment.json").write_text(json.dumps(result, default=str, indent=2) + "\n")
    print(
        json.dumps(
            {
                key: result[key]
                for key in (
                    "old_pid",
                    "new_pid",
                    "old_pid_exit_verified",
                    "business_and_producer_unchanged",
                    "execution_readiness",
                )
            }
        )
    )


if __name__ == "__main__":
    main()
