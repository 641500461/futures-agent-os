"""Small deterministic checks for human-readable cash and account verification."""

import pytest
from verify_csv import cents, entries, funds, flow


def test_cents_are_exact():
    assert cents("-20.03") == -2003 and cents("1000000.00") == 10**8
    with pytest.raises(ValueError):
        cents("1.023")


def sample():
    return dict(
        序号="1",
        入场交易日="2023-01-03",
        退出交易日="2023-01-03",
        毛额元="100.32",
        手续费元="3.50",
        滑点元="8.00",
        风险估计元="700.00",
        净额元="88.82",
        入场前权益元="1000000.00",
        退出后权益元="1000088.82",
        预算元="1000.00",
    )


def test_written_cny_fields_carry_through_deductions_and_ledger():
    row = sample()
    stats = entries([row])
    assert stats["trades"] == 1 and stats["net"] == 8882
    with pytest.raises(ValueError, match="TRADE_CASH"):
        entries([{**row, "滑点元": "7.99"}])
    with pytest.raises(ValueError, match="TRADE_BEFORE"):
        entries([{**row, "入场前权益元": "999999.99"}])
    with pytest.raises(ValueError, match="OVERLAP"):
        entries([row, row])
    with pytest.raises(ValueError, match="RISK"):
        entries([{**row, "风险估计元": "1000.01"}])


def test_nonoverlapping_annual_checks_keep_opening_drawdowns():
    assert funds([[0, -100], [2, 50], [3, -75]], 5) == (-125, 125)
    with pytest.raises(ValueError, match="SERIES_ORDER"):
        funds([[1, 0], [1, 50]], 2)


def test_funnel_rejects_double_counting_and_false_retries():
    v = dict(
        交易日=4,
        信号=2,
        空仓无信号=1,
        条件不可用=0,
        占仓日=2,
        持仓跳过信号=1,
        开仓=1,
        预算拦截=0,
        保证金不足=0,
        价格越界=0,
        无量=0,
        发起重试=1,
        重试成交=1,
    )
    flow(v)
    with pytest.raises(ValueError, match="SIGNAL"):
        flow(dict(v, 信号=3))
    with pytest.raises(ValueError, match="RETRY"):
        flow(dict(v, 发起重试=0))
