"""Offline staging checks; never starts observer or connects to production."""

import pytest
import importlib.util
from datetime import timedelta
import hashlib
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("nov6_v5_observer", Path(__file__).with_name("observer.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_all_bounds_and_explicit_partial_scope():
    now = m.CLOSE - timedelta(hours=1)
    assert not m.should_stop(now, 0, 0, 0)
    for values in [(m.STOP, 0, 0, 0), (now, m.MAX_ROWS, 0, 0), (now, 0, m.MAX_BYTES, 0), (now, 0, 0, m.MAX_ERRORS)]:
        assert m.should_stop(*values)
    assert m.REPO.joinpath("pyproject.toml").exists()
    assert len(m.JOBS) == 4


def test_select_allowlist_and_exact_generation_source_filters():
    assert all(q.lower().startswith("select ") for q in m.QUERIES.values())
    for key in ("runs", "traces", "artifacts"):
        assert ":generation" in m.QUERIES[key] and ":config" in m.QUERIES[key]
        assert ":scope" in m.QUERIES[key] and ":since" in m.QUERIES[key]
    assert "limit" in " ".join(m.QUERIES.values()).lower()


def test_preserves_exact_q4_reference_closure_locally(tmp_path):
    root = tmp_path / "source"
    dest = tmp_path / "preserved"
    ident = "dataset_00000000-0000-7000-8000-000000000001"
    content = b"synthetic-local-only-not-market"
    sha = hashlib.sha256(content).hexdigest()
    (root / "objects").mkdir(parents=True)
    (root / "objects" / sha).write_bytes(content)
    path = root / "manifests/normalized_pit" / (ident + ".json")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"content_hash": "sha256:" + sha, "upstream_manifest_ids": []}))
    result = m.preserve_q4("source:" + ident, root, dest)
    assert result["status"] == "PRESERVED_LOCAL_ONLY"
    assert (dest / "objects" / sha).read_bytes() == content
    assert result["manifest_ids"] == [ident]
    assert m.preserve_q4("opaque-ref", root, dest)["status"] == "NO_DATASET_ID_IN_SOURCE_REF"


@pytest.mark.parametrize("exact", [True, False])
def test_batch_archive_resolves_exact_snapshot_id_and_never_nearby_quote(tmp_path, monkeypatch, exact):
    import os
    from datetime import datetime, UTC
    from futures_agent_os.shared_kernel import EntityId

    repo = tmp_path / "repository"
    private = tmp_path / "private"
    private.mkdir()
    root = repo / ".runtime/grok-tq-data"
    (root / "objects").mkdir(parents=True)
    ident = "dataset_00000000-0000-7000-8000-000000000001"
    at = datetime(2026, 11, 6, 6, tzinfo=UTC)
    content = json.dumps({"as_of": {"recorded_at": at.isoformat()}}).encode()
    sha = hashlib.sha256(content).hexdigest()
    (root / "objects" / sha).write_bytes(content)
    path = root / "manifests/normalized_pit" / (ident + ".json")
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "content_hash": "sha256:" + sha,
                "upstream_manifest_ids": [],
                "dataset_id": ident,
                "instrument_universe": ["SHFE.AG2612"],
                "quality": {"level": "Q4_EXECUTION"},
            }
        )
    )
    os.utime(path, (at.timestamp(), at.timestamp()))
    snapshot = (
        str(EntityId.deterministic("market_snapshot", f"tqsdk-q4:{ident}:EXECUTION").value)
        if exact
        else "00000000-0000-7000-8000-000000000099"
    )
    (private / "samples.jsonl").write_text(
        json.dumps({"quote": [{"snapshot_id": snapshot, "as_of": at.isoformat()}]}) + "\n"
    )
    monkeypatch.setattr(m, "REPO", repo)
    monkeypatch.setattr(m, "PRIVATE", private)
    result = m.preserve_recorded_quotes()
    assert result["preserved_count"] == int(exact)
    assert result["full_stream_preserved"] is False
    assert result["unmatched_snapshot_ids"] == ([] if exact else [snapshot])


def test_existing_partial_archive_never_counts_as_preserved(tmp_path):
    root = tmp_path / "source"
    dest = tmp_path / "archive"
    ident = "dataset_00000000-0000-7000-8000-000000000001"
    content = b"synthetic-only"
    sha = hashlib.sha256(content).hexdigest()
    (root / "objects").mkdir(parents=True)
    (root / "objects" / sha).write_bytes(content)
    path = root / "manifests/normalized_pit" / (ident + ".json")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"content_hash": "sha256:" + sha, "upstream_manifest_ids": []}))
    m.preserve_q4(ident, root, dest)
    (dest / "objects" / sha).write_bytes(b"partial")
    with pytest.raises(ValueError, match="INCOMPLETE_OR_DIFFERENT"):
        m.preserve_q4(ident, root, dest)


def test_five_consecutive_oversize_successful_queries_stop_instead_of_resetting():
    from datetime import datetime, UTC

    errors = 0
    for _ in range(m.MAX_ERRORS):
        line, errors = m.encode_sample({"large": "x" * (513 * 1024)}, errors, True)
        assert "OVERSIZE_SAMPLE_GAP" in line
    assert errors == m.MAX_ERRORS
    assert m.should_stop(datetime(2026, 11, 6, 6, tzinfo=UTC), 0, 0, errors)
    assert m.encode_sample({"small": "valid"}, errors, True)[1] == 0


def test_owner_query_finds_native_intent_via_nested_plan_and_exact_pinned_workflow():
    """Synthetic SQL query fixture, not a domain order/field-trade claim."""
    import sqlite3

    connection = sqlite3.connect(":memory:")
    for schema in ("fao", "agent_shadow", "agent_checkpoint"):
        connection.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
    connection.executescript("""
    CREATE TABLE fao.arch_trade_intent(request_key TEXT,outcome TEXT,reason TEXT,order_id TEXT,recorded_at TEXT,requested TEXT);
    CREATE TABLE agent_checkpoint.v3_autonomy_workflow_run(run_id TEXT,trigger_payload TEXT,created_at TEXT);
    CREATE TABLE agent_shadow.expert_trace(run_id TEXT,task_key TEXT,content TEXT);
    CREATE TABLE agent_shadow.artifact(run_id TEXT,kind TEXT,content TEXT);
    """)
    account = "simulation_account_00000000-0000-7000-8000-000000000001"
    day = "2026-11-06T06:00:00+00:00"
    binding = {"hypothesis_ref": "synthetic-hypothesis-only"}
    trigger = {"account_id": account, "instrument": "SHFE.AG2612", "decision_scope": "prod-ag2612-simulation"}
    claim = {"generation": "15", "config_version": "fixture-config"}
    connection.execute(
        "INSERT INTO agent_checkpoint.v3_autonomy_workflow_run VALUES(?,?,?)", ("fixture-run", json.dumps(trigger), day)
    )
    connection.execute(
        "INSERT INTO agent_shadow.expert_trace VALUES(?,?,?)",
        ("fixture-run", "arch007:producer-claim", json.dumps({"producer_claim": claim})),
    )
    connection.execute(
        "INSERT INTO agent_shadow.artifact VALUES(?,?,?)",
        ("fixture-run", "OPPORTUNITY_SCAN", json.dumps({"research_result": {"research_binding": binding}})),
    )
    connection.execute(
        "INSERT INTO fao.arch_trade_intent VALUES(?,?,?,?,?,?)",
        ("arch007:fixture-run", "DEFER", "fixture only", None, day, json.dumps({"plan": {"account_id": account}})),
    )
    params = {
        "account_id": account,
        "instrument": "SHFE.AG2612",
        "scope": "prod-ag2612-simulation",
        "generation": "15",
        "config": "fixture-config",
        "since": "2026-11-06T00:00:00+00:00",
    }
    rows = connection.execute(m.QUERIES["owner"], params).fetchall()
    assert len(rows) == 1 and json.loads(rows[0][5]) == claim and json.loads(rows[0][6]) == binding
    assert connection.execute(m.QUERIES["owner"], dict(params, generation="14")).fetchall() == []
    connection.close()


def test_sample_reads_actual_activation_status_field_with_no_external_calls(tmp_path, monkeypatch):
    from datetime import datetime, UTC

    repo = tmp_path / "repo"
    base = repo / ".runtime/arch008-research-inputs/provider-environment-v4"
    base.mkdir(parents=True)
    active = base / "active.json"
    active.write_text(json.dumps({"status": "ACTIVE", "scope": "RESEARCH_ONLY_NO_EXECUTION_AUTHORITY"}))
    (base / "research-config.json").write_text(
        json.dumps({"activation_file": str(active), "qualification_file": str(base / "absent-qualification.json")})
    )

    class Result:
        def __init__(self, scalar=None, rows=()):
            self.value = scalar
            self.rows = rows

        def scalar_one(self):
            return self.value

        def mappings(self):
            return self.rows

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def rollback(self):
            return None

        def execute(self, sql, params=None):
            value = str(sql)
            if "show transaction_read_only" in value:
                return Result("on")
            if "show transaction_isolation" in value:
                return Result("repeatable read")
            if "transaction_timestamp" in value:
                return Result(datetime(2026, 11, 6, 6, tzinfo=UTC))
            if "fixture_producer" in value:
                return Result(rows=[{"generation": 15, "config_match": True}])
            return Result()

    class Engine:
        def connect(self):
            return Connection()

    monkeypatch.setattr(m, "REPO", repo)
    monkeypatch.setattr(m, "QUERIES", {"producer": "select fixture_producer", "quote": "select fixture_quote"})
    monkeypatch.setattr(m, "services", lambda: {})
    cfg = {
        "account_id": "simulation_account_00000000-0000-7000-8000-000000000001",
        "decision_scope": "fixture",
        "instrument": "SHFE.AG2612",
        "config_version": "fixture-config",
    }
    row = m.sample(Engine(), cfg, 15, "2026-11-06T00:00:00+00:00")
    assert row["runtime_research_activation"]["status"] == "ACTIVE"
    assert "state" not in row["runtime_research_activation"]


def test_night_candidate_bounds_and_current_research_configuration():
    assert m.STOP.isoformat() == "2026-11-07T02:40:00+08:00"
    assert m.CLOSE.isoformat() == "2026-11-07T02:30:00+08:00"
    assert m.MAX_ROWS == 400
    assert m.PRIVATE.name == "night-observer-v5"
    source = Path(m.__file__).read_text()
    assert "provider-environment-v4/research-config.json" in source
    assert "refresh-config-candidate-20261106-v1.json" not in source
