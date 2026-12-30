"""Daily provider labels are uninterpreted RAW evidence, never closed/decision bars."""

from datetime import timedelta
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

from test_arch_008_research_bars import NOW, grant, inputs
from futures_agent_os.adapters.tqsdk_research_bars import fetch_research_bars, store_daily_raw_inspection


def test_daily_raw_fetch_is_exact_bounded_and_does_not_reinterpret_future_labels(tmp_path):
    rows = inputs()[0]
    rows[-1]["datetime"] = int((NOW + timedelta(days=1)).timestamp()) * 1_000_000_000

    class Serial:
        def to_dict(self, method):
            return rows

    class Api:
        closed = False

        def get_kline_serial(self, symbol, duration, data_length):
            assert (symbol, duration, data_length) == ("SHFE.ag2612", 86400, 6)
            return Serial()

        def close(self):
            self.closed = True

    api = Api()
    with patch("futures_agent_os.adapters.tqsdk_quotes.load_tq_credentials", return_value=("offline", "")):
        actual, acquired = fetch_research_bars(
            grant=grant(),
            credentials_file=tmp_path / "not-read",
            data_length=6,
            duration_seconds=86400,
            inspection_daily=True,
            api_factory=lambda *args: api,
            clock=lambda: NOW,
        )
    assert api.closed and actual[-1]["datetime"] == rows[-1]["datetime"]
    path = store_daily_raw_inspection(
        actual,
        grant=grant(),
        root=tmp_path / "private",
        acquired_at=acquired,
        calendar_source_sha256="0" * 64,
        calendar=inputs()[-1],
    )
    value = json.loads(path.read_text())
    assert value["provider_rows"][-1]["datetime"] == str(rows[-1]["datetime"])
    assert (
        value["normalized"]
        is value["closed_bar_claim"]
        is value["decision_eligible"]
        is value["sql_publication"]
        is False
    )
    assert value["quality_assessed"] is False
    assert not (tmp_path / "private" / "manifests").exists()
    assert (
        store_daily_raw_inspection(
            actual,
            grant=grant(),
            root=tmp_path / "private",
            acquired_at=acquired,
            calendar_source_sha256="0" * 64,
            calendar=inputs()[-1],
        )
        == path
    )


def test_daily_native_fetch_bounds_block_before_credentials(tmp_path):
    for count, duration, flag in [(11, 86400, True), (6, 60, True), (6, 86401, False)]:
        with pytest.raises(ValueError):
            fetch_research_bars(
                grant=grant(),
                credentials_file=tmp_path / "nonexistent",
                data_length=count,
                duration_seconds=duration,
                inspection_daily=flag,
                clock=lambda: NOW,
            )


def load_cli():
    spec = importlib.util.spec_from_file_location("daily_raw_cli", Path("scripts/capture_tqsdk_research_bars.py"))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    return cli


def test_daily_raw_cli_never_normalizes_or_connects_database(tmp_path, monkeypatch, capsys):
    cli = load_cli()
    rows, _, tick, calendar = inputs()
    g = tmp_path / "grant.json"
    g.write_text(json.dumps(grant()))
    ref = tmp_path / "ref.json"
    ref.write_text(
        json.dumps(
            {
                "instrument": "SHFE.AG2612",
                "tick_size": tick.to_dict(),
                "reference_ref": "fixture:tick",
                "acquired_at": "2026-08-01T00:00:00Z",
            }
        )
    )
    cal = tmp_path / "calendar.json"
    cal.write_text("{}")
    monkeypatch.setattr(cli, "load_contract_calendar", lambda *args, **kwargs: calendar)

    def forbidden(*args, **kwargs):
        raise AssertionError("raw inspection cannot normalize/publish")

    monkeypatch.setattr(cli, "create_engine", forbidden)
    monkeypatch.setattr(cli, "store_research_bars", forbidden)

    def fake_fetch(**kwargs):
        assert kwargs["inspection_daily"] is True and kwargs["duration_seconds"] == 86400 and kwargs["data_length"] == 6
        return rows, NOW

    monkeypatch.setattr(cli, "fetch_research_bars", fake_fetch)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture",
            "--grant-file",
            str(g),
            "--credentials-file",
            str(tmp_path / "not-read"),
            "--reference-file",
            str(ref),
            "--calendar-file",
            str(cal),
            "--calendar-sha256",
            hashlib.sha256(cal.read_bytes()).hexdigest(),
            "--root",
            str(tmp_path / "raw"),
            "--data-length",
            "6",
            "--duration-seconds",
            "86400",
            "--timeout-seconds",
            "30",
            "--no-publish",
            "--inspect-daily-raw-only",
            "--worker",
        ],
    )
    assert cli.main() == 0
    value = json.loads(capsys.readouterr().out)
    assert value["status"] == "DAILY_RAW_INSPECTION_ONLY"
    assert value["normalized"] is value["decision_eligible"] is value["sql_publication"] is False


def test_daily_raw_cli_rejects_sql_target_before_fetch(tmp_path, monkeypatch, capsys):
    cli = load_cli()
    g = tmp_path / "grant.json"
    g.write_text(json.dumps(grant()))

    def forbidden(**kwargs):
        raise AssertionError("rights/mode validation must precede source fetch")

    monkeypatch.setattr(cli, "fetch_research_bars", forbidden)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture",
            "--grant-file",
            str(g),
            "--credentials-file",
            "not-read",
            "--reference-file",
            "not-read",
            "--calendar-file",
            "not-read",
            "--calendar-sha256",
            "0" * 64,
            "--root",
            str(tmp_path / "store"),
            "--database-url",
            "not-a-database",
            "--duration-seconds",
            "86400",
            "--data-length",
            "6",
            "--inspect-daily-raw-only",
            "--worker",
        ],
    )
    assert cli.main() == 1
    assert json.loads(capsys.readouterr().out)["stage"] == "SOURCE_GRANT"
    assert not (tmp_path / "store").exists()
