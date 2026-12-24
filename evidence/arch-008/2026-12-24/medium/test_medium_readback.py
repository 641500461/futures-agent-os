import pytest
from verify_medium_tables import value, position, flow, fee_check


def test_cash_movements_are_fen_precise_and_ordered():
    assert value("-12345.01") == -1234501
    with pytest.raises(ValueError, match="PRECISION"):
        value("0.001")
    assert position([[0, 500], [2, -1500], [3, 2000]])[1:] == (1000, 1500)
    with pytest.raises(ValueError, match="DATES"):
        position([[1, 100], [1, 200]])


def test_duplicate_opportunity_and_missing_fee_are_detected():
    counts = dict(
        可判品种日=50,
        原始信号=12,
        未触发=38,
        持仓跳过=2,
        预算拦截=4,
        保证金拦截=0,
        同日冲突=2,
        价格越界=0,
        无量=0,
        开仓=4,
    )
    flow(counts)
    with pytest.raises(ValueError, match="ADMISSION"):
        flow(dict(counts, 开仓=5))
    m = dict(
        笔数=1,
        保护退出=0,
        到期退出=1,
        换月退出=0,
        年度收尾=0,
        其他退出=0,
        累计收益百分比="0.001",
        毛额元="22.00",
        净额元="10.00",
        手续费元="2.00",
        滑点元="10.00",
        薄量扣减元="0.00",
    )
    assert fee_check(m) == 1000
    with pytest.raises(ValueError, match="AMOUNT"):
        fee_check(dict(m, 滑点元="0.00"))
