"""Collector boundary checks, including live enforced read-only DB transaction."""

import importlib.util
from datetime import timedelta
import json
from pathlib import Path
from sqlalchemy import create_engine, text

spec = importlib.util.spec_from_file_location("collector", Path(__file__).with_name("collector.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


def test_time_boundary_classification():
    assert c.classify(c.START - timedelta(microseconds=1)) == "PARTIAL_BEFORE_CANDIDATE"
    assert c.classify(c.START) == "CANDIDATE_ENVELOPE_NOT_CERTIFIED"
    assert c.classify(c.CLOSE) == "POST_CANDIDATE_CLOSE"


def test_all_termination_bounds():
    now = c.START
    assert not c.should_stop(now, 0, 0, 0)
    for values in [(c.STOP, 0, 0, 0), (now, c.MAX_SAMPLES, 0, 0), (now, 0, c.MAX_BYTES, 0), (now, 0, 0, c.MAX_ERRORS)]:
        assert c.should_stop(*values)


def test_query_allowlist_and_business_scope():
    assert all(q.lower().startswith("select ") for q in c.QUERIES.values())
    for k in ["producer", "producer_count"]:
        assert "account_uuid" in c.QUERIES[k] and "scope" in c.QUERIES[k]
    for k in ["runs", "traces"]:
        assert (
            ":account_id" in c.QUERIES[k]
            and ":instrument" in c.QUERIES[k]
            and ":since" in c.QUERIES[k]
            and ":scope" in c.QUERIES[k]
        )
    assert "stop_token is not null" in c.QUERIES["control"]
    assert "stop_token" not in "".join(v for k, v in c.QUERIES.items() if k != "control")


def test_redacts_full_hash_entropy():
    assert "a" * 64 not in c.redact({"hash": "a" * 64})


def test_live_read_only_and_actual_snapshot():
    engine = create_engine(
        "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp", connect_args={"options": c.READ_ONLY_OPTIONS}
    )
    with engine.connect() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        assert db.execute(text("show transaction_read_only")).scalar_one() == "on"
        assert db.execute(text("show transaction_isolation")).scalar_one() == "repeatable read"
        db.rollback()
    cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
    sample = c.sample(engine, cfg)
    assert sample["transaction_read_only"] == "on"
    assert len(sample["producer"]) == 1 and sample["producer"][0]["config_match"]
    assert sample["quote"][0]["instrument"] == cfg["instrument"]
    encoded = c.redact(sample)
    assert "password" not in encoded.lower() and "stop_token" not in encoded and "FAO_DATABASE_URL" not in encoded
    assert not __import__("re").search(r"[0-9a-f]{64}", encoded)
