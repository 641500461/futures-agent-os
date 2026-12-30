"""Independent readonly IPC/closed-boundary probes. No DB/model/service calls."""

from datetime import datetime, timedelta
from pathlib import Path
import importlib.util
import os
import socket
import pytest
from futures_agent_os.adapters import pilot_current_q4 as port
from test_pilot_current_q4 import build_pair

B = Path(__file__).resolve().parents[1] / "strategy-phase/resume-current-sources"
spec = importlib.util.spec_from_file_location("independent_ram_source_guard", B / "source_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def test_health_opcode_never_reads_quotes_and_unknown_opcode_has_no_action(tmp_path, monkeypatch):
    ingress, rules, _ = build_pair()

    def forbidden(*a, **k):
        pytest.fail("HEALTH_QUERY_READ_MARKET")

    monkeypatch.setattr(ingress, "current_snapshots", forbidden)
    before = dict(ingress._snapshots)
    status = {s: {"thread_alive": True, "error_present": False} for s in ingress.instruments}
    server = port.CurrentQ4Server.start(tmp_path, ingress, "fixed-config", rules, lambda: status)
    try:
        result = port.fetch_pair(tmp_path, os.getpid(), health_only=True)
        assert result["kind"] == "MAINTENANCE_MAIN_STATUS" and result["schedulers"] == status
        assert result["pid"] == os.getpid() and result["config_version"] == "fixed-config"
        assert "sources" not in result and "cutoff" not in result and ingress._snapshots == before
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(2)
            c.connect(str(server.path))
            c.sendall(b"X")
            raw = c.recv(1000)
        assert raw == b'{"unavailable": "UNKNOWN_READ"}\n'
    finally:
        server.close()


def test_repeated_pair_read_preserves_all_market_facts():
    ingress, rules, at = build_pair()
    before = {k: tuple(v) for k, v in ingress._snapshots.items()}
    research = {k: tuple(v) for k, v in ingress._research.items()}
    left = port.paired_read(ingress, "cfg", rules, at)
    right = port.paired_read(ingress, "cfg", rules, at + timedelta(seconds=2))
    assert left["sources"] == right["sources"] and left["cutoff"] != right["cutoff"]
    assert before == {k: tuple(v) for k, v in ingress._snapshots.items()} and research == {
        k: tuple(v) for k, v in ingress._research.items()
    }


@pytest.mark.parametrize(
    "when,accepted",
    [
        ("2026-11-16T15:10:52+08:00", False),
        ("2026-11-16T15:11:00+08:00", True),
        ("2026-11-16T20:54:59.999999+08:00", True),
        ("2026-11-16T20:55:00+08:00", False),
        ("2026-11-17T15:11:00+08:00", False),
    ],
)
def test_closed_attestation_exact_acquired_and_auction_boundaries(when, accepted):
    import json

    att = json.loads((B / "dated-session-match.json").read_text())
    if accepted:
        proof = guard.closed_session_proof(att, datetime.fromisoformat(when))
        assert proof["certified_instruments"] == [] and proof["execution_readiness"] == "NOT_CERTIFIED"
    else:
        with pytest.raises(ValueError):
            guard.closed_session_proof(att, datetime.fromisoformat(when))
