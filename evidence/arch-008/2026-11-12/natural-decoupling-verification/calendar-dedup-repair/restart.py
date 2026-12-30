"""One authorized same-config restart after canonical pause and flat checks."""

from datetime import UTC, datetime
from pathlib import Path
import hashlib
import json
import os
import re
import subprocess
import time
from sqlalchemy import create_engine, text

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[4]
label = "com.qiu.futures-agent-os.event-quote-pilot"
service = f"gui/{os.getuid()}/{label}"
old_pid = 31506
r = {"started_at": datetime.now(UTC).isoformat(), "label": label, "old_pid": old_pid, "stage": "PREFLIGHT"}


def save():
    (BASE / "restart.json").write_text(json.dumps(r, ensure_ascii=False, indent=2, default=str) + "\n")


save()
assert (
    json.loads((BASE / "independent-review.json").read_text())["verdict"]
    == "ACCEPT_CANDIDATE_FOR_CONTROLLED_SAME_SCOPE_INSTALL_ONLY"
)
sha = hashlib.sha256((ROOT / "src/futures_agent_os/agent_orchestration/v3_parallel.py").read_bytes()).hexdigest()
assert sha == "08ec984c3cadbbfddc9873babb696e347e33242ad6a8dfe5834c9655c6c456e9"
r["source_sha256"] = sha
r["calendar_source_sha256"] = hashlib.sha256(
    (ROOT / "src/futures_agent_os/adapters/tqsdk_session_status.py").read_bytes()
).hexdigest()
assert r["calendar_source_sha256"] == "b742b3078b1d4cc0acec1ba12557eb0875c615cb5f17a0725422e528f9d6b63a"
r["log_offset"] = (ROOT / ".runtime/maint004/service.log").stat().st_size
r["stderr_offset"] = (ROOT / ".runtime/maint004/service.stderr.log").stat().st_size
before = json.loads((BASE / "before-pause.json").read_text())
assert all(hashlib.sha256((ROOT / p).read_bytes()).hexdigest() == h for p, h in before["file_hashes"].items())
engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp")
with engine.connect() as c:
    c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    ctrl = dict(
        c.execute(text("SELECT paused,stop_token IS NOT NULL fenced FROM fao.grok_operator_control WHERE singleton"))
        .mappings()
        .one()
    )
    counts = dict(
        c.execute(
            text(
                "SELECT (SELECT count(*) FROM fao.grok_simulation_lot) lots,(SELECT count(*) FROM fao.grok_simulation_order WHERE status NOT IN ('FILLED','CANCELLED','REJECTED')) working"
            )
        )
        .mappings()
        .one()
    )
    cmd = dict(
        c.execute(
            text(
                "SELECT request_id,status,processed_at FROM fao.grok_operator_command WHERE request_id='arch008-calendar-dedup-pause-20261112'"
            )
        )
        .mappings()
        .one()
    )
    assert (
        ctrl == {"paused": True, "fenced": False}
        and counts == {"lots": 0, "working": 0}
        and cmd["status"] == "COMPLETED"
    )
    r.update(post_pause_control=ctrl, post_pause_counts=counts, pause=cmd)
    c.rollback()
engine.dispose()
probe = subprocess.run(["launchctl", "print", service], capture_output=True, text=True)
m = re.search(r"^\s*pid = (\d+)\s*$", probe.stdout, re.M)
assert m and int(m[1]) == old_pid
r["stage"] = "PAUSED_FLAT_OLD_PID_VERIFIED"
save()
stop = subprocess.run(["launchctl", "bootout", service], capture_output=True, text=True)
r["bootout_exit"] = stop.returncode
save()
assert stop.returncode == 0
end = time.monotonic() + 45
while time.monotonic() < end:
    try:
        os.kill(old_pid, 0)
    except ProcessLookupError:
        break
    time.sleep(0.2)
else:
    raise RuntimeError("OLD_PID_DID_NOT_EXIT")
probe = subprocess.run(["launchctl", "print", service], capture_output=True, text=True)
assert probe.returncode != 0
r.update(old_pid_exit_verified=True, label_unloaded=True, stage="STOPPED")
save()
start = subprocess.run(
    ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(Path.home() / "Library/LaunchAgents" / f"{label}.plist")],
    capture_output=True,
    text=True,
)
r["bootstrap_exit"] = start.returncode
save()
assert start.returncode == 0
end = time.monotonic() + 15
while time.monotonic() < end:
    probe = subprocess.run(["launchctl", "print", service], capture_output=True, text=True)
    m = re.search(r"^\s*pid = (\d+)\s*$", probe.stdout, re.M)
    if m:
        break
    time.sleep(0.2)
assert m and int(m[1]) != old_pid
r.update(new_pid=int(m[1]), stage="NEW_PID_NOT_YET_READY", completed_at=datetime.now(UTC).isoformat())
save()
print(json.dumps(r, ensure_ascii=False, default=str))
