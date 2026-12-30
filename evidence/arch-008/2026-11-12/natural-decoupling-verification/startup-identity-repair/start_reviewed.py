"""Controlled same-scope start of exact independently reviewed source; never resumes."""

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
review = json.loads((BASE / "independent-candidate-review.json").read_text())
assert review["verdict"] == "ACCEPT_IDENTITY_ONLY_CANDIDATE_FOR_CONTROLLED_INSTALLATION"
for p, h in review["source_sha256"].items():
    assert hashlib.sha256((ROOT / p).read_bytes()).hexdigest() == h
assert (
    hashlib.sha256((ROOT / "src/futures_agent_os/agent_orchestration/v3_parallel.py").read_bytes()).hexdigest()
    == "08ec984c3cadbbfddc9873babb696e347e33242ad6a8dfe5834c9655c6c456e9"
)
before = json.loads((BASE.parent / "dependency-skip-repair/before-pause.json").read_text())
for p, h in before["file_hashes"].items():
    assert hashlib.sha256((ROOT / p).read_bytes()).hexdigest() == h
service = f"gui/{os.getuid()}/com.qiu.futures-agent-os.event-quote-pilot"
assert subprocess.run(["launchctl", "print", service], capture_output=True).returncode != 0
with create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp").connect() as c:
    c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    ctrl = dict(
        c.execute(
            text(
                "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"
            )
        )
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
    prod = dict(
        c.execute(
            text(
                "SELECT producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE decision_scope='main-lh-i-simulation'"
            )
        )
        .mappings()
        .one()
    )
    assert ctrl == {
        "paused": True,
        "fenced": False,
        "request_id": "arch008-dependency-skip-pause-20261112",
    } and counts == {"lots": 0, "working": 0}
    assert prod == before["producer"][0]
    econ = {
        t: dict(
            c.execute(
                text(
                    f"SELECT count(*) n,md5(COALESCE(string_agg(row_to_json(t)::text,E'\\n' ORDER BY row_to_json(t)::text),'')) hash FROM {t} t"
                )
            )
            .mappings()
            .one()
        )
        for t in before["economic_fingerprints"]
    }
    assert econ == before["economic_fingerprints"]
log = ROOT / ".runtime/maint004/service.log"
err = ROOT / ".runtime/maint004/service.stderr.log"
r = {
    "started_at": datetime.now(UTC).isoformat(),
    "source_hashes": review["source_sha256"],
    "source_v3_parallel": "08ec984c3cadbbfddc9873babb696e347e33242ad6a8dfe5834c9655c6c456e9",
    "control": ctrl,
    "counts": counts,
    "producer": prod,
    "economic_unchanged": True,
    "log_offset": log.stat().st_size,
    "stderr_offset": err.stat().st_size,
    "status": "PREFLIGHT_PASSED",
}


def save():
    (BASE / "deployment.json").write_text(json.dumps(r, ensure_ascii=False, indent=2, default=str) + "\n")


save()
x = subprocess.run(
    [
        "launchctl",
        "bootstrap",
        f"gui/{os.getuid()}",
        str(Path.home() / "Library/LaunchAgents/com.qiu.futures-agent-os.event-quote-pilot.plist"),
    ],
    capture_output=True,
    text=True,
)
r["bootstrap_exit"] = x.returncode
save()
assert x.returncode == 0
end = time.monotonic() + 15
while time.monotonic() < end:
    x = subprocess.run(["launchctl", "print", service], capture_output=True, text=True)
    m = re.search(r"^\s*pid = (\d+)\s*$", x.stdout, re.M)
    if m:
        break
    time.sleep(0.2)
assert m
r.update(new_pid=int(m[1]), status="NEW_PID_NOT_YET_READY", pid_observed_at=datetime.now(UTC).isoformat())
save()
print(json.dumps(r, ensure_ascii=False, default=str))
