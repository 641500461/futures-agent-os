"""LOCAL-006 bounded, read-only multi-variety observation contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from typing import Callable
from zoneinfo import ZoneInfo

import pytest

from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError, observe_tq_quotes
from futures_agent_os.cli import main


def _quote(at: datetime, actual: str) -> SimpleNamespace:
    return SimpleNamespace(
        datetime=at.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None).isoformat(sep=" "),
        underlying_symbol=actual,
        last_price=3500,
        bid_price1=3499,
        ask_price1=3501,
        bid_volume1=2,
        ask_volume1=3,
    )


class FakeApi:
    def __init__(self, references: dict[str, SimpleNamespace], changes: list[Callable[[], None]]) -> None:
        self.references = references
        self.changes = changes
        self.closed = False

    def get_quote(self, symbol: str) -> SimpleNamespace:
        return self.references[symbol]

    def wait_update(self, deadline: float) -> bool:
        assert deadline > 0
        if not self.changes:
            return False
        self.changes.pop(0)()
        return True

    def close(self) -> None:
        self.closed = True


def test_multi_variety_observation_deduplicates_and_has_no_raw_prices() -> None:
    at = datetime.now(UTC) - timedelta(seconds=3)
    symbols = ("KQ.m@SHFE.rb", "KQ.m@DCE.i", "KQ.m@CZCE.MA")
    refs = dict(
        zip(symbols, (_quote(at, "SHFE.rb2701"), _quote(at, "DCE.i2701"), _quote(at, "CZCE.MA610")), strict=True)
    )

    def new_update() -> None:
        refs[symbols[1]].datetime = _quote(at + timedelta(seconds=1), "DCE.i2701").datetime

    api = FakeApi(refs, [lambda: None, new_update])
    result = observe_tq_quotes(
        symbols, duration_seconds=2, max_updates=1, account="x", password="x", api_factory=lambda _a, _p: api
    )
    assert result.accepted_updates == 1
    assert tuple(item.sample_count for item in result.symbols) == (1, 2, 1)
    payload = result.to_dict()
    assert payload["execution_authority"] is False
    assert payload["decision_eligible"] is False
    assert payload["quality_status"] == "SOURCE_UPDATES_PARTIAL"
    assert "last_price" not in json.dumps(payload)
    assert "3500" not in json.dumps(payload)
    assert api.closed


@pytest.mark.parametrize("change", ("rollover", "backward", "conflict", "crossed"))
def test_observation_fails_closed_on_source_drift(change: str) -> None:
    at = datetime.now(UTC) - timedelta(seconds=3)
    symbol = "KQ.m@DCE.i"
    ref = _quote(at, "DCE.i2701")

    def mutate() -> None:
        if change == "rollover":
            ref.underlying_symbol = "DCE.i2705"
            ref.datetime = _quote(at + timedelta(seconds=1), "DCE.i2705").datetime
        elif change == "backward":
            ref.datetime = _quote(at - timedelta(seconds=1), "DCE.i2701").datetime
        elif change == "conflict":
            ref.last_price = 3502
        else:
            ref.bid_price1 = 3502

    api = FakeApi({symbol: ref}, [mutate])
    with pytest.raises(TqQuoteError):
        observe_tq_quotes((symbol,), duration_seconds=2, account="x", password="x", api_factory=lambda _a, _p: api)
    assert api.closed


def test_missing_initial_quote_times_out_and_closes() -> None:
    api = FakeApi({"KQ.m@DCE.i": SimpleNamespace(datetime="", underlying_symbol="")}, [])
    with pytest.raises(TqQuoteError, match="timed out"):
        observe_tq_quotes(
            ("KQ.m@DCE.i",), duration_seconds=1, account="x", password="x", api_factory=lambda _a, _p: api
        )
    assert api.closed


def test_quiet_source_is_not_reported_as_continuously_updated() -> None:
    at = datetime.now(UTC) - timedelta(seconds=1)
    api = FakeApi({"KQ.m@DCE.i": _quote(at, "DCE.i2701")}, [])
    result = observe_tq_quotes(
        ("KQ.m@DCE.i",), duration_seconds=1, account="x", password="x", api_factory=lambda _a, _p: api
    )
    assert result.to_dict()["quality_status"] == "SOURCE_UPDATES_PARTIAL"
    assert result.accepted_updates == 0


@pytest.mark.parametrize("duration,max_updates", ((0, 1), (301, 1), (1, 0), (1, 10001)))
def test_observation_rejects_unbounded_limits(duration: int, max_updates: int) -> None:
    with pytest.raises(TqQuoteError, match="bounded limits"):
        observe_tq_quotes(("KQ.m@DCE.i",), duration_seconds=duration, max_updates=max_updates)


def test_observe_cli_missing_credentials_fails_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("FAO_TQSDK_ACCOUNT", raising=False)
    monkeypatch.delenv("FAO_TQSDK_PASSWORD", raising=False)
    assert main(["market-data", "observe", "--symbols", "KQ.m@DCE.i"]) == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "RuntimeError", "status": "FAILED_CLOSED"}
