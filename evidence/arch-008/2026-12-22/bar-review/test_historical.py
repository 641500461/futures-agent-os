"""No intra-minute price order is inferred from OHLC bars."""

from datetime import date
from decimal import Decimal as D

from historical import close, sessions, trial
import pytest

from futures_agent_os.agent_orchestration.bar_candidate import Candle, Economics

COST = Economics.from_parameters(
    dict(
        tick_size="1", multiplier="10", fees={k: dict(basis="CNY_PER_LOT", value="0") for k in ("open", "close_today")}
    )
)


def bar(o=100, hi=101, lo=99, c=100, v=5):
    return Candle(*map(D, (o, hi, lo, c, v)))


def signal(side):
    return dict(
        direction="LONG" if side == 1 else "SHORT",
        stop=str(100 - side * 4),
        target=str(100 + side * 8),
        entry_lower="99",
        entry_upper="101",
    )


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("wait", [60, 180, 240])
def test_stop_first_on_double_touch_and_entry_bar_only_after_open(side, wait):
    bars = [bar()] * 16
    bars[wait // 60] = bar(100, 110, 90)
    t = trial(signal(side), COST, bars, wait)
    assert t["exit_minute"] == wait // 60 and t["exit"] == "STOP" and t["ambiguous"] and t["net"]["1"] == "-60"
    assert t["opposite"]["exit"] == "STOP"
    bars[wait // 60 - 1] = bar(100, 110, 90)
    assert trial(signal(side), COST, bars, wait) == dict(status="STOP_BEFORE_ENTRY")


@pytest.mark.parametrize("side", [1, -1])
def test_gap_through_stop_uses_open_and_favorable_gap_is_capped(side):
    bars = [bar()] * 16
    bars[5] = bar(100 - side * 12, 115, 85)
    a = trial(signal(side), COST, bars, 180)
    assert not a["intrabar"] and a["net"]["0"] == "-120"
    assert a["opposite"]["net"]["0"] == "80" and not a["opposite"]["ambiguous"]
    bars[5] = bar()
    bars[15] = bar(100 + side * 3, 115, 85)
    t = trial(signal(side), COST, bars, 180)
    assert t["exit"] == "TIME" and t["net"]["1"] == "10" and not t["ambiguous"]


def test_missing_context_and_null_volume_never_imply_fills():
    bars = [bar()] * 16
    bars[1] = None
    assert trial(signal(1), COST, bars, 180)["status"] == "MISSING_WAIT_BAR"
    bars[1] = bar(100, 109)
    assert trial(signal(1), COST, bars, 180)["status"] == "TARGET_BEFORE_ENTRY"
    bars[1] = bar()
    bars[3] = bar(v=0)
    assert trial(signal(1), COST, bars, 180)["status"] == "MISSING_ENTRY_BAR"
    bars[3] = bar(102, 103, 101, 102)
    assert trial(signal(1), COST, bars, 180)["status"] == "ENTRY_BAND"
    bars[3] = bar()
    bars[4] = None
    assert trial(signal(1), COST, bars, 180)["gap"]
    bars[15] = None
    assert close(bars, COST, 3, D(100), D(96), D(108), 1)["status"] == "UNRESOLVED"


def test_session_uses_previous_exchange_day_and_avoids_holiday():
    friday = date(2026, 12, 18)
    monday = date(2026, 12, 21)
    assert sessions("SHFE.AU2702", monday, friday)[0][1].date() == friday
    assert len(sessions("DCE.LH2701", monday, friday)) == 3
    assert len(sessions("DCE.I2701", date(2026, 10, 8), date(2026, 9, 30))) == 3
