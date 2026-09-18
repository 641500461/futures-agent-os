"""LOCAL-007 current-contract metadata is a candidate, not a rule registry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from futures_agent_os.adapters.tqsdk_contract_metadata import (
    normalize_tq_contract_metadata,
    read_tq_contract_metadata,
)
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError
from futures_agent_os.cli import main


def _raw(at: datetime, actual: str = "DCE.i2701") -> dict[str, object]:
    return {
        "datetime": at.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None).isoformat(sep=" "),
        "underlying_symbol": actual,
        "last_price": 710.5,
        "bid_price1": 710,
        "ask_price1": 711,
        "bid_volume1": 20,
        "ask_volume1": 30,
        "instrument_id": actual,
        "exchange_id": "DCE",
        "product_id": "i",
        "ins_class": "FUTURE",
        "expired": False,
        "price_tick": 0.5,
        "price_decs": 1,
        "volume_multiple": 100.0,
        "lower_limit": 650.0,
        "upper_limit": 750.0,
        "min_limit_order_volume": 1,
        "expire_datetime": (at + timedelta(days=120)).timestamp(),
        "trading_time": {
            "day": [["09:00:00", "10:15:00"], ["10:30:00", "11:30:00"]],
            "night": [["21:00:00", "23:00:00"]],
        },
    }


def test_valid_metadata_is_hashed_candidate_with_explicit_rule_gaps() -> None:
    at = datetime.now(UTC) - timedelta(seconds=2)
    candidate = normalize_tq_contract_metadata(
        "KQ.m@DCE.i", "DCE.i2701", _raw(at), acquired_at=at + timedelta(seconds=1)
    )
    payload = candidate.to_dict()
    assert payload["actual_contract"] == "DCE.i2701"
    assert payload["price_tick"] == "0.5"
    assert payload["volume_multiple"] == 100
    assert payload["rules_eligible"] is False
    assert payload["decision_eligible"] is False
    assert payload["execution_authority"] is False
    assert "open_close_close_today_fee_schedule" in payload["unresolved_rule_fields"]
    assert payload["content_sha256"] == candidate.to_dict()["content_sha256"]
    assert "last_price" not in json.dumps(payload)


@pytest.mark.parametrize(
    ("field", "bad_value"),
    (
        ("instrument_id", "DCE.i2705"),
        ("exchange_id", "SHFE"),
        ("product_id", "m"),
        ("ins_class", "OPTION"),
        ("expired", True),
        ("price_tick", float("nan")),
        ("price_decs", 0),
        ("volume_multiple", 100.5),
        ("lower_limit", 800),
        ("upper_limit", 750.25),
        ("min_limit_order_volume", 0),
        ("trading_time", {"day": [["11:30:00", "10:30:00"]], "night": []}),
    ),
)
def test_bad_metadata_fails_closed(field: str, bad_value: object) -> None:
    at = datetime.now(UTC) - timedelta(seconds=2)
    raw = _raw(at)
    raw[field] = bad_value
    with pytest.raises(TqQuoteError):
        normalize_tq_contract_metadata("KQ.m@DCE.i", "DCE.i2701", raw, acquired_at=at + timedelta(seconds=1))


def test_expired_metadata_and_wrong_main_binding_fail_closed() -> None:
    at = datetime.now(UTC) - timedelta(seconds=2)
    raw = _raw(at)
    raw["expire_datetime"] = (at - timedelta(days=1)).timestamp()
    with pytest.raises(TqQuoteError, match="past its acquisition expiry"):
        normalize_tq_contract_metadata("KQ.m@DCE.i", "DCE.i2701", raw, acquired_at=at + timedelta(seconds=1))
    raw["expire_datetime"] = (at + timedelta(milliseconds=500)).timestamp()
    with pytest.raises(TqQuoteError, match="past its acquisition expiry"):
        normalize_tq_contract_metadata("KQ.m@DCE.i", "DCE.i2701", raw, acquired_at=at + timedelta(seconds=1))
    with pytest.raises(TqQuoteError, match="differs from requested variety"):
        normalize_tq_contract_metadata("KQ.m@SHFE.rb", "DCE.i2701", _raw(at), acquired_at=at + timedelta(seconds=1))


def test_read_only_metadata_session_closes() -> None:
    at = datetime.now(UTC) - timedelta(seconds=2)
    raw = _raw(at)
    main = SimpleNamespace(**raw)
    actual = SimpleNamespace(**{**raw, "trading_time": SimpleNamespace(**raw["trading_time"])})

    class FakeApi:
        closed = False

        def get_quote(self, symbol: str) -> SimpleNamespace:
            return main if symbol == "KQ.m@DCE.i" else actual

        def wait_update(self, deadline: float) -> bool:
            raise AssertionError("source objects are populated")

        def close(self) -> None:
            self.closed = True

    api = FakeApi()
    result = read_tq_contract_metadata("KQ.m@DCE.i", account="x", password="x", api_factory=lambda _a, _p: api)
    assert result.actual_contract == "DCE.i2701"
    assert api.closed


def test_contract_probe_cli_missing_credentials_fails_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("FAO_TQSDK_ACCOUNT", raising=False)
    monkeypatch.delenv("FAO_TQSDK_PASSWORD", raising=False)
    assert main(["market-data", "contract-probe", "--symbols", "KQ.m@DCE.i"]) == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "RuntimeError", "status": "FAILED_CLOSED"}
