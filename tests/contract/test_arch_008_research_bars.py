"""Synthetic input tests for the real-source connector; never log in to TqSdk."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
import json
from dataclasses import replace

import pytest

from futures_agent_os.adapters.tqsdk_research_bars import (
    FIELDS,
    SOURCE,
    store_research_bars,
    validate_grant,
)
from futures_agent_os.reference_market_data import (
    DatasetLayer,
    Instrument,
    LocalFileDataStore,
    initial_acceptance_trading_calendar,
)
from futures_agent_os.shared_kernel import Price

NOW = datetime(2026, 8, 25, 1, 4, tzinfo=UTC)


def inputs():
    calendar = initial_acceptance_trading_calendar()
    instrument = Instrument(calendar.schedules[0].variety, "2612")
    rows = []
    for index in range(4):
        start = NOW - timedelta(minutes=4 - index)
        rows.append(
            {
                "id": index,
                "datetime": int(start.timestamp()) * 1_000_000_000,
                "open": 100,
                "high": 103,
                "low": 99,
                "close": 102,
                "volume": 12,
                "open_oi": 200,
                "close_oi": 201,
            }
        )
    return rows, instrument, Price("1", "CNY", "CNY/kg", 0), calendar


def grant():
    return {
        "schema_version": "tqsdk-research-bar-grant/1",
        "source_ref": SOURCE,
        "instrument": "SHFE.AG2612",
        "allowed_uses": ["RESEARCH", "LOCAL_RAW_RETENTION"],
        "fields": sorted(FIELDS),
        "environment": "LOCAL_ONLY",
        "redistribution_allowed": False,
        "recorded_at": "2026-08-01T00:00:00Z",
        "effective_until": "2027-08-01T00:00:00Z",
        "source_use_evidence_ref": "fixture:reviewed-terms",
        "source_use_evidence_sha256": "a" * 64,
        "account_entitlement_ref": "fixture:entitlement",
        "account_entitlement_sha256": "b" * 64,
        "operator_evidence_ref": "fixture:operator",
    }


def stored(root: Path, rows=None, acquired=NOW):
    original, instrument, tick, calendar = inputs()
    return store_research_bars(
        original if rows is None else rows,
        instrument=instrument,
        tick=tick,
        calendar=calendar,
        reference_ref="fixture:exact-ag-tick",
        grant=grant(),
        root=root,
        acquired_at=acquired,
        ingested_at=acquired,
        duration_seconds=60,
    )


def test_closed_provider_bars_have_real_semantics_and_newest_never_promoted(tmp_path):
    manifest = stored(tmp_path)
    dataset = LocalFileDataStore(tmp_path, DatasetLayer.NORMALIZED_PIT).get(manifest.dataset_id)
    content = json.loads(dataset.content)
    assert len(content["bars"]) == 3  # newest ends before NOW too, but no successor proves finality
    assert content["bars"][-1]["volume"] == "12" and content["bars"][-1]["close_oi"] == "201"
    assert manifest.quality.level.value == "Q2_RESEARCH"
    assert content["execution_authority"] is False
    assert content["bars"][0]["trading_date"] == "2026-08-25"
    assert manifest.provenance.acquired_at.value == NOW
    assert content["acquired_at"] == NOW.isoformat()  # older history is available NOW, never at event time


@pytest.mark.parametrize(
    "change",
    [
        {"source_ref": "tqsdk:quote:v1"},
        {"redistribution_allowed": True},
        {"source_use_evidence_ref": ""},
        {"account_entitlement_ref": ""},
        {"allowed_uses": ["RESEARCH"]},
        {"effective_until": "2026-08-24T00:00:00Z"},
        {"recorded_at": "2026-08-26T00:00:00Z"},
    ],
)
def test_rights_are_exact_source_field_use_and_pit_scoped(change):
    with pytest.raises(ValueError):
        validate_grant({**grant(), **change}, NOW, instrument="SHFE.AG2612")


@pytest.mark.parametrize(
    "field,value",
    [
        ("open", float("nan")),
        ("close", float("inf")),
        ("volume", -1),
        ("open_oi", 1.5),
        ("close_oi", None),
        ("high", 99),
        ("low", 104),
        ("close", 102.5),
        ("id", -1),
        ("datetime", 0),
    ],
)
def test_invalid_source_numbers_fail_before_files(tmp_path, field, value):
    rows, *_ = inputs()
    rows[0][field] = value
    with pytest.raises(ValueError):
        stored(tmp_path, rows)
    assert not list(tmp_path.iterdir())


def test_wrong_contract_duplicate_reverse_gap_and_session_crossing_rejected(tmp_path):
    rows, instrument, tick, calendar = inputs()
    with pytest.raises(ValueError):
        store_research_bars(
            rows,
            instrument=replace(instrument, delivery_code="2701"),
            tick=tick,
            calendar=calendar,
            acquired_at=NOW,
            ingested_at=NOW,
            grant=grant(),
            reference_ref="fixture:tick",
            root=tmp_path,
        )
    with pytest.raises(ValueError):
        stored(tmp_path, [rows[0], rows[0], *rows[1:]])
    with pytest.raises(ValueError):
        stored(tmp_path, list(reversed(rows)))
    with pytest.raises(ValueError, match="GAP"):
        stored(tmp_path, [rows[0], *rows[2:]])
    for row in rows:
        row["datetime"] -= 60 * 60 * 1_000_000_000
    with pytest.raises(ValueError, match="SESSION"):
        stored(tmp_path, rows)


def test_immutable_retry_same_id_and_later_acquisition_is_new_revision_observation(tmp_path):
    first = stored(tmp_path)
    second = stored(tmp_path)
    assert first == second
    rows, *_ = inputs()
    rows[0]["volume"] = 15
    later = stored(tmp_path, rows, acquired=NOW + timedelta(seconds=1))
    assert later.dataset_id != first.dataset_id
    assert LocalFileDataStore(tmp_path, DatasetLayer.NORMALIZED_PIT).get(first.dataset_id).manifest == first


def test_missing_rights_blocks_before_credential_or_network(tmp_path):
    from futures_agent_os.adapters.tqsdk_research_bars import fetch_research_bars

    called = []
    with pytest.raises(ValueError):
        fetch_research_bars(
            grant={},
            credentials_file=tmp_path / "nonexistent",
            api_factory=lambda *args: called.append(args),
            clock=lambda: NOW,
        )
    assert called == []


def test_fetch_exact_contract_no_trading_and_always_closes(tmp_path):
    from futures_agent_os.adapters.tqsdk_research_bars import fetch_research_bars

    credentials = tmp_path / "credentials.toml"
    credentials.write_text('[tqsdk]\naccount="offline-fixture"\npassword=""\n')
    # Test credential loading is injected; no literal usable credential or SDK session.
    from unittest.mock import patch

    class Serial:
        def to_dict(self, method):
            assert method == "records"
            return inputs()[0]

    class Api:
        closed = False

        def get_kline_serial(self, symbol, duration, data_length):
            assert (symbol, duration, data_length) == ("SHFE.ag2612", 60, 201)
            return Serial()

        def close(self):
            self.closed = True

    api = Api()
    with patch("futures_agent_os.adapters.tqsdk_quotes.load_tq_credentials", return_value=("offline", "")):
        rows, acquired = fetch_research_bars(
            grant=grant(), credentials_file=credentials, api_factory=lambda *args: api, clock=lambda: NOW
        )
    assert api.closed and len(rows) == 4 and acquired == NOW


def test_future_successor_cannot_attest_past_bar_close(tmp_path):
    rows, *_ = inputs()
    rows[-1]["datetime"] = int((NOW + timedelta(hours=1)).timestamp()) * 1_000_000_000
    with pytest.raises(ValueError, match="NOT_CLOSED"):
        stored(tmp_path, rows)


def test_skipped_whole_continuous_phase_is_not_a_legitimate_rest(tmp_path):
    # Actual fixture has 09:00-10:15,10:30-11:30,13:30-15:00 Shanghai phases.
    # Skip all10:30-11:30 while touching both neighboring phase boundaries.
    rows, *_ = inputs()
    starts = [
        datetime(2026, 8, 25, 2, 14, tzinfo=UTC),
        datetime(2026, 8, 25, 5, 30, tzinfo=UTC),
        datetime(2026, 8, 25, 5, 31, tzinfo=UTC),
    ]
    rows = rows[:3]
    for row, start in zip(rows, starts):
        row["datetime"] = int(start.timestamp()) * 1_000_000_000
    with pytest.raises(ValueError, match="GAP"):
        stored(tmp_path, rows, acquired=datetime(2026, 8, 25, 5, 33, tzinfo=UTC))


def test_canonical_adjacent_phases_allow_the_declared_rest(tmp_path):
    rows, *_ = inputs()
    starts = [
        datetime(2026, 8, 25, 2, 14, tzinfo=UTC),
        datetime(2026, 8, 25, 2, 30, tzinfo=UTC),
        datetime(2026, 8, 25, 2, 31, tzinfo=UTC),
    ]
    rows = rows[:3]
    for row, start in zip(rows, starts):
        row["datetime"] = int(start.timestamp()) * 1_000_000_000
    result = stored(tmp_path, rows, acquired=datetime(2026, 8, 25, 2, 33, tzinfo=UTC))
    assert result.coverage.end.value == datetime(2026, 8, 25, 2, 31, tzinfo=UTC)


def test_decision_use_must_be_explicit_and_execution_use_is_not_accepted():
    authorized = {**grant(), "allowed_uses": ["RESEARCH", "LOCAL_RAW_RETENTION", "SIMULATION_DECISION"]}
    assert validate_grant(authorized, NOW) != validate_grant(grant(), NOW)
    with pytest.raises(ValueError):
        validate_grant({**authorized, "allowed_uses": [*authorized["allowed_uses"], "SIMULATION_EXECUTION"]}, NOW)


@pytest.mark.parametrize("unchanged", [False, True])
def test_store_only_cli_never_constructs_a_database_engine(tmp_path, monkeypatch, capsys, unchanged):
    import hashlib
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("bar_cli", Path("scripts/capture_tqsdk_research_bars.py"))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    rows, _, tick, calendar = inputs()
    grant_file = tmp_path / "grant.json"
    grant_file.write_text(json.dumps(grant()))
    ref = tmp_path / "ref.json"
    ref.write_text(
        json.dumps(
            {
                "instrument": "SHFE.AG2612",
                "tick_size": tick.to_dict(),
                "reference_ref": "fixture:exact-ag-tick",
                "acquired_at": "2026-08-01T00:00:00Z",
            }
        )
    )
    cal = tmp_path / "calendar.json"
    cal.write_text(json.dumps({"schedules": [{"variety": "SHFE.AG"}], "closures": [], "reference_events": []}))
    monkeypatch.setattr(cli, "load_tq_trading_calendar", lambda *args, **kwargs: calendar)
    monkeypatch.setattr(cli, "fetch_research_bars", lambda **kwargs: (rows, NOW))

    def forbid_engine(*args, **kwargs):
        raise AssertionError("store-only must not connect SQL")

    monkeypatch.setattr(cli, "create_engine", forbid_engine)
    prior = stored(tmp_path / "store") if unchanged else None
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture",
            "--grant-file",
            str(grant_file),
            "--credentials-file",
            str(tmp_path / "not-read"),
            "--reference-file",
            str(ref),
            "--calendar-file",
            str(cal),
            "--calendar-sha256",
            hashlib.sha256(cal.read_bytes()).hexdigest(),
            "--root",
            str(tmp_path / "store"),
            "--no-publish",
            "--worker",
            *(["--skip-unchanged-dataset", str(prior.dataset_id)] if prior else []),
        ],
    )
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == (
        "UNCHANGED_CLOSED_RESEARCH_BARS" if unchanged else "RESEARCH_BARS_CAPTURED_NOT_PUBLISHED"
    )
    if prior:
        assert len(list((tmp_path / "store" / "manifests").rglob("*.json"))) == 2


def test_cli_scopes_verified_multi_variety_calendar_without_mutating_pin(tmp_path, monkeypatch):
    import hashlib
    import importlib.util

    spec = importlib.util.spec_from_file_location("bar_cli_calendar", Path("scripts/capture_tqsdk_research_bars.py"))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    value = {
        "schema_version": "tqsdk-trading-calendar-release-v1",
        "release_version": 1,
        "schedules": [{"variety": "SHFE.AG"}, {"variety": "SHFE.AU"}],
        "closures": [{"exchange": "SHFE"}, {"exchange": "DCE"}],
        "reference_events": [{"exchange": "SHFE"}, {"exchange": "DCE"}],
    }
    path = tmp_path / "pin.json"
    path.write_text(json.dumps(value))
    original = path.read_bytes()

    def strict_loader(scoped, **kwargs):
        body = json.loads(scoped.read_text())
        assert body["schedules"] == [{"variety": "SHFE.AG"}]
        assert body["closures"] == [{"exchange": "SHFE"}] and body["reference_events"] == [{"exchange": "SHFE"}]
        return inputs()[-1]

    monkeypatch.setattr(cli, "load_tq_trading_calendar", strict_loader)
    assert (
        cli.load_contract_calendar(path, hashlib.sha256(original).hexdigest(), NOW, instrument="SHFE.AG2612")
        == inputs()[-1]
    )
    assert path.read_bytes() == original
    with pytest.raises(ValueError, match="PINNED"):
        cli.load_contract_calendar(path, "0" * 64, NOW, instrument="SHFE.AG2612")


def test_backtest_use_is_separate_explicit_optional_grant():
    original = grant()
    revised = {**original, "allowed_uses": [*original["allowed_uses"], "SIMULATION_DECISION", "BACKTEST"]}
    assert "BACKTEST" not in original["allowed_uses"]
    assert validate_grant(revised, NOW) != validate_grant(original, NOW)


def capture_nonpilot_contract(tmp_path, duration, payload_version=2):
    """Replay a synthetic SDK acquisition for a configured nonpilot contract."""
    from unittest.mock import patch
    from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument
    from futures_agent_os.adapters.tqsdk_research_bars import fetch_research_bars
    from futures_agent_os.reference_market_data import trading_calendar_content_sha256

    rows, _, tick, original = inputs()
    instrument = parse_instrument("DCE.M2701")
    schedules = tuple(
        replace(s, exchange=instrument.exchange, variety=instrument.variety)
        for s in original.schedules
        if s.variety.reference_id == "SHFE.AG"
    )
    closures = tuple(replace(c, exchange=instrument.exchange) for c in original.closures if c.exchange.value == "SHFE")
    events = tuple(
        replace(e, exchange=instrument.exchange) for e in original.reference_events if e.exchange.value == "SHFE"
    )
    calendar = replace(
        original,
        schedules=schedules,
        closures=closures,
        reference_events=events,
        expected_content_sha256=trading_calendar_content_sha256(schedules, closures, events),
    )
    acquired = NOW + timedelta(minutes=20)
    for index, row in enumerate(rows):
        row["datetime"] = (
            int((NOW - timedelta(minutes=4) + timedelta(seconds=duration * index)).timestamp()) * 1_000_000_000
        )
    authorization = {**grant(), "instrument": instrument.reference_id}

    class Serial:
        def to_dict(self, method):
            return rows

    class Api:
        closed = False

        def get_kline_serial(self, symbol, seconds, data_length):
            assert (symbol, seconds, data_length) == ("DCE.m2701", duration, 4)
            return Serial()

        def close(self):
            self.closed = True

    api = Api()
    with patch("futures_agent_os.adapters.tqsdk_quotes.load_tq_credentials", return_value=("offline", "")):
        captured, at = fetch_research_bars(
            grant=authorization,
            instrument=instrument.reference_id,
            credentials_file=tmp_path / "unused",
            data_length=4,
            duration_seconds=duration,
            clock=lambda: acquired,
            api_factory=lambda *args: api,
        )
    assert api.closed
    manifest = store_research_bars(
        captured,
        instrument=instrument,
        tick=tick,
        reference_ref="fixture:m-tick",
        calendar=calendar,
        grant=authorization,
        root=tmp_path,
        acquired_at=at,
        ingested_at=at,
        duration_seconds=duration,
    )
    if payload_version == 1:
        # A preserved /1 acquisition remains readable without rewriting it in place.
        from futures_agent_os.reference_market_data import StoredDataset, sha256_digest
        from futures_agent_os.shared_kernel import EntityId

        store = LocalFileDataStore(tmp_path, DatasetLayer.NORMALIZED_PIT)
        payload = json.loads(store.get(manifest.dataset_id).content)
        payload["schema_version"] = "tqsdk-research-bars/1"
        content = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        manifest = replace(
            manifest,
            dataset_id=EntityId.deterministic("dataset", "legacy:" + sha256_digest(content)),
            content_hash=sha256_digest(content),
        )
        store.put(StoredDataset(manifest, content))
    assert manifest.instrument_universe == ("DCE.M2701",)
    assert manifest.provenance.source_uri == "tqsdk://kline/DCE.m2701"
    return manifest, acquired


@pytest.mark.parametrize("duration", [60, 300])
@pytest.mark.parametrize("payload_version", [1, 2])
def test_configured_nonpilot_contract_capture_publish_and_read_offline(tmp_path, duration, payload_version):
    from futures_agent_os.adapters.tqsdk_research_bars import publish_research_bars, read_research_bars

    manifest, acquired = capture_nonpilot_contract(tmp_path, duration, payload_version)

    class Result:
        def __init__(self, value):
            self.value = value

        def scalar_one(self):
            return self.value

        def mappings(self):
            return self

        def one(self):
            return self.value

        def all(self):
            return self.value

    class Catalog:
        publication = None

        def execute(self, statement, params=None):
            sql = str(statement)
            if sql == "SELECT clock_timestamp()":
                return Result(acquired)
            if sql.startswith("SHOW transaction_"):
                return Result("on" if "read_only" in sql else "repeatable read")
            if sql.startswith("INSERT"):
                self.publication = {
                    "dataset_id": params["id"],
                    "instrument": params["instrument"],
                    "source_ref": params["source"],
                    "purpose": "RESEARCH",
                    "grant_sha256": params["grant"],
                    "manifest_sha256": params["manifest"],
                    "content_hash": params["content"],
                    "acquired_at": params["acquired"],
                    "ingested_at": params["ingested"],
                    "published_at": acquired,
                    "metadata": json.loads(params["metadata"]),
                }
                return Result(None)
            if "WHERE dataset_id=" in sql:
                return Result(self.publication)
            assert params["instrument"] == "DCE.M2701" and params["duration"] == duration
            return Result([self.publication])

    catalog = Catalog()
    publish_research_bars(catalog, tmp_path, manifest)
    projection = read_research_bars(
        catalog,
        tmp_path,
        instrument=manifest.instrument_universe[0],
        as_of=acquired,
        duration_seconds=duration,
        min_bars=2,
    )
    assert projection["research_bar_status"] == "READY"
    assert len(projection["research_bars"]) == 3
    assert projection["research_bar_execution_authority"] is False
    phase = projection["research_bars"][0]
    selected = read_research_bars(
        catalog,
        tmp_path,
        instrument=manifest.instrument_universe[0],
        as_of=acquired,
        duration_seconds=duration,
        min_bars=2,
        phase_start=datetime.fromisoformat(phase["phase_start"]),
        phase_end=datetime.fromisoformat(phase["phase_end"]),
    )
    assert len(selected["research_bars"]) == 3
    assert selected["research_bar_coverage"]["selection_scope"] == "EXACT_SOURCE_PHASE"
    empty = read_research_bars(
        catalog,
        tmp_path,
        instrument=manifest.instrument_universe[0],
        as_of=acquired,
        duration_seconds=duration,
        min_bars=2,
        phase_start=datetime.fromisoformat(phase["phase_start"]) + timedelta(minutes=1),
        phase_end=datetime.fromisoformat(phase["phase_end"]),
    )
    assert empty["research_bar_status"] == "NEED_MORE_DATA" and not empty["research_bars"]


def test_mismatched_grant_blocks_before_credentials_for_configured_contract(tmp_path):
    from futures_agent_os.adapters.tqsdk_research_bars import fetch_research_bars

    with pytest.raises(ValueError, match="SCOPE"):
        fetch_research_bars(
            grant=grant(),
            instrument="DCE.M2701",
            credentials_file=tmp_path / "missing",
            clock=lambda: NOW,
            api_factory=lambda *args: pytest.fail("no API permitted"),
        )


@pytest.mark.parametrize(
    "canonical,symbol",
    [
        ("SHFE.CU2701", "SHFE.cu2701"),
        ("DCE.M2701", "DCE.m2701"),
        ("INE.SC2701", "INE.sc2701"),
        ("CZCE.SR701", "CZCE.SR701"),
        ("CFFEX.IF2701", "CFFEX.IF2701"),
    ],
)
def test_configured_identity_preserves_canonical_id_and_exchange_sdk_casing(canonical, symbol):
    from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument, sdk_symbol

    assert parse_instrument(canonical).reference_id == canonical
    assert sdk_symbol(canonical) == symbol


@pytest.mark.parametrize("value", ["DCE.m2701", " DCE.M2701", "KQ.m@DCE.m", "DCE.M", "CZCE.SR2701", "UNKNOWN.M2701"])
def test_configured_identity_rejects_noncanonical_or_continuous_contracts(value):
    from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument

    with pytest.raises(ValueError):
        parse_instrument(value)
