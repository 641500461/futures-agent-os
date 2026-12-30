"""Small deterministic checks for human-readable cash and account verification."""

import pytest
from verify_csv import cents, entries, funds, flow, friday_totals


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


def test_friday_book_detects_double_posts_and_missing_open_pnl():
    entry = dict(
        历史周五="2025-12-26",
        本周开仓="1",
        本周平仓="0",
        本周净变化元="238.80",
        本周重试成交="0",
        累计净额元="238.80",
        累计手续费及滑点元="11.20",
        周末持仓="DCE.c2603",
        累计已实现元="0.00",
        未平仓净浮动元="238.80",
        累计日末最大回撤元="12.30",
        累计超限笔数="0",
    )
    close = dict(
        entry,
        历史周五="2026-01-02",
        本周开仓="0",
        本周平仓="1",
        本周净变化元="58.80",
        累计净额元="297.60",
        累计手续费及滑点元="22.40",
        周末持仓="",
        累计已实现元="297.60",
        未平仓净浮动元="0.00",
    )
    assert friday_totals([entry, close])["net"] == 29760
    for invalid, why in [
        ([entry, dict(close, 本周净变化元="297.60")], "WEEK_MOVE"),
        ([dict(entry, 未平仓净浮动元="0")], "WEEK_MARK"),
        ([entry, entry], "WEEK_ORDER"),
        ([entry, dict(close, 累计手续费及滑点元="0.00")], "WEEK_CUMULATIVE"),
        ([entry, dict(close, 本周平仓="0")], "WEEK_POSITION"),
    ]:
        with pytest.raises(ValueError, match=why):
            friday_totals(invalid)
