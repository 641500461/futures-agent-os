"""The read-only multi-variety TqSdk source stays fail-closed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError, load_tq_credentials, normalize_tq_quote, read_tq_quotes
from futures_agent_os.cli import main


def _raw(at: datetime, underlying: str) -> dict[str, object]:
    return {
        "datetime": at.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None).isoformat(sep=" "),
        "underlying_symbol": underlying,
        "last_price": 3500.5,
        "bid_price1": 3500,
        "ask_price1": 3501,
        "bid_volume1": 4,
        "ask_volume1": 6,
    }


@pytest.mark.parametrize(
    ("main", "actual"),
    (
        ("KQ.m@SHFE.rb", "SHFE.rb2610"),
        ("KQ.m@DCE.i", "DCE.i2609"),
        ("KQ.m@CZCE.MA", "CZCE.MA609"),
        ("KQ.m@INE.sc", "INE.sc2610"),
        ("KQ.m@CFFEX.IF", "CFFEX.IF2609"),
    ),
)
def test_non_ag_cu_main_quote_binds_real_contract(main: str, actual: str) -> None:
    now = datetime(2026, 9, 18, 1, 0, tzinfo=UTC)
    fact = normalize_tq_quote(main, _raw(now, actual), acquired_at=now)
    assert fact.actual_contract == actual
    assert fact.source_time == now
    assert fact.to_dict()["source_ref"] == "tqsdk:quote:v1"


def test_listed_contract_quote_does_not_depend_on_main_alias() -> None:
    now = datetime(2026, 9, 18, 1, 0, tzinfo=UTC)
    raw = _raw(now, "")
    fact = normalize_tq_quote("DCE.i2609", raw, acquired_at=now)
    assert fact.actual_contract == "DCE.i2609"


def test_v1_ignores_partial_provider_limit_metadata_but_dynamic_opt_in_rejects_it() -> None:
    now = datetime(2026, 9, 18, 1, 0, tzinfo=UTC)
    raw = _raw(now, "DCE.i2609")
    raw["lower_limit"] = 3000
    assert normalize_tq_quote("DCE.i2609", raw, acquired_at=now).lower_limit is None
    with pytest.raises(TqQuoteError, match="incomplete"):
        normalize_tq_quote("DCE.i2609", raw, acquired_at=now, require_daily_limits=True)


@pytest.mark.parametrize(
    ("requested", "underlying"),
    (
        ("KQ.m@SHFE.rb", "SHFE.cu2610"),
        ("KQ.m@DCE.i", "SHFE.i2610"),
        ("KQ.m@CZCE.MA", "CZCE.MA2609"),
        ("KQ.m@SHFE.rb", "KQ.m@SHFE.rb"),
        ("KQ.m@GFEX.si", "GFEX.si2610"),
    ),
)
def test_rejects_unresolved_or_wrong_actual_contract(requested: str, underlying: str) -> None:
    now = datetime(2026, 9, 18, 1, 0, tzinfo=UTC)
    with pytest.raises(TqQuoteError):
        normalize_tq_quote(requested, _raw(now, underlying), acquired_at=now)


@pytest.mark.parametrize("seconds", (-1, 121))
def test_rejects_future_or_stale_source_time(seconds: int) -> None:
    now = datetime(2026, 9, 18, 1, 0, tzinfo=UTC)
    with pytest.raises(TqQuoteError, match="future-dated or stale"):
        normalize_tq_quote("KQ.m@DCE.i", _raw(now - timedelta(seconds=seconds), "DCE.i2609"), acquired_at=now)


@pytest.mark.parametrize(
    ("field", "value"),
    (("datetime", ""), ("last_price", float("nan")), ("bid_price1", None), ("bid_volume1", 0), ("ask_price1", 3499)),
)
def test_rejects_missing_nonfinite_or_crossed_quote(field: str, value: object) -> None:
    now = datetime(2026, 9, 18, 1, 0, tzinfo=UTC)
    raw = _raw(now, "DCE.i2609")
    raw[field] = value
    with pytest.raises(TqQuoteError):
        normalize_tq_quote("KQ.m@DCE.i", raw, acquired_at=now)


def test_read_only_session_supports_multiple_sources_and_closes() -> None:
    now = datetime.now(UTC)
    symbols = ("KQ.m@DCE.i", "KQ.m@CZCE.MA")
    references = {
        symbol: SimpleNamespace(**_raw(now, actual))
        for symbol, actual in zip(symbols, ("DCE.i2609", "CZCE.MA609"), strict=True)
    }

    class FakeApi:
        closed = False

        def get_quote(self, symbol: str):
            return references[symbol]

        def wait_update(self, deadline: float) -> bool:
            raise AssertionError("already populated quote should not wait")

        def close(self) -> None:
            self.closed = True

    api = FakeApi()
    result = read_tq_quotes(symbols, account="test-account", password="test-password", api_factory=lambda _a, _p: api)
    assert tuple(item.actual_contract for item in result) == ("DCE.i2609", "CZCE.MA609")
    assert api.closed


def test_subscription_timeout_fails_closed_and_closes() -> None:
    class FakeApi:
        closed = False

        def get_quote(self, _symbol: str):
            return SimpleNamespace(datetime="", underlying_symbol="")

        def wait_update(self, deadline: float) -> bool:
            assert deadline > 0
            return False

        def close(self) -> None:
            self.closed = True

    api = FakeApi()
    with pytest.raises(TqQuoteError, match="timed out"):
        read_tq_quotes(("KQ.m@DCE.i",), account="test-account", password="x", api_factory=lambda _a, _p: api)
    assert api.closed


def test_vendor_error_does_not_leak_its_message() -> None:
    def broken_api(_account: str, _password: str):
        raise RuntimeError("provider-internal-sensitive-text")

    with pytest.raises(TqQuoteError, match="TqSdk initialization failed") as captured:
        read_tq_quotes(("KQ.m@DCE.i",), account="test-account", password="x", api_factory=broken_api)
    assert "provider-internal-sensitive-text" not in str(captured.value)


def test_credentials_must_be_supplied_by_new_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FAO_TQSDK_ACCOUNT", raising=False)
    monkeypatch.delenv("FAO_TQSDK_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="FAO_TQSDK_ACCOUNT"):
        read_tq_quotes(("KQ.m@DCE.i",))


def test_probe_cli_without_new_credentials_fails_without_exposing_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("FAO_TQSDK_ACCOUNT", raising=False)
    monkeypatch.delenv("FAO_TQSDK_PASSWORD", raising=False)
    assert main(["market-data", "probe", "--symbols", "KQ.m@DCE.i"]) == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "RuntimeError", "status": "FAILED_CLOSED"}


def test_private_new_project_credential_file(tmp_path: Path) -> None:
    path = tmp_path / "tqsdk.toml"
    path.write_text('[tqsdk]\naccount = "x"\npassword = "x"\n')
    path.chmod(0o600)
    assert load_tq_credentials(path) == ("x", "x")


def test_credential_file_rejects_broad_permissions_and_symlink(tmp_path: Path) -> None:
    path = tmp_path / "tqsdk.toml"
    path.write_text('[tqsdk]\naccount = "x"\npassword = "x"\n')
    path.chmod(0o644)
    with pytest.raises(RuntimeError, match="private"):
        load_tq_credentials(path)
    path.chmod(0o600)
    alias = tmp_path / "alias.toml"
    alias.symlink_to(path)
    with pytest.raises(RuntimeError, match="symlink"):
        load_tq_credentials(alias)


def test_invalid_credential_file_does_not_expose_content(tmp_path: Path) -> None:
    path = tmp_path / "tqsdk.toml"
    path.write_text('sensitive-unparseable-text = "')
    path.chmod(0o600)
    with pytest.raises(RuntimeError) as captured:
        load_tq_credentials(path)
    assert "sensitive-unparseable-text" not in str(captured.value)
