from copy import deepcopy
import pytest
from swing_base import PRODUCTS, SCOPES, START, NAMES
from swing_rules import POOLS, CORE
from swing_book import FIXED
from swing_eval import MIX
from swing_labels import MODE, label
from swing_fit import trained_for
from swing_export import totals, csvbytes, cash
from verify_swing import cents, check_trades, table, check_fit


def sample_ticket():
    return dict(
        开仓交易日="2024-06-04",
        平仓交易日="2024-06-07",
        开仓时刻="2024-06-03 21:00",
        平仓时刻="2024-06-07 10:00",
        开仓前权益元="1000000.00",
        平仓后权益元="1000088.00",
        预留资金元="12000",
        单笔上限元="1000.00",
        口径="单笔预算限制",
        事前风险元="950.00",
        毛利元="100.00",
        开仓费元="1",
        平仓费元="1",
        开滑点元="5",
        平滑点元="5",
        净额元="88.00",
    )


def test_consumer_detects_omissions_or_cost_tampering():
    correct = dict(trades=1, net=8800, slip=1000, fee=200, annual={"2024": 8800})
    check_trades([sample_ticket()], correct)
    with pytest.raises(ValueError, match="RECEIPT_COST"):
        check_trades([dict(sample_ticket(), 平滑点元="4.99")], correct)
    with pytest.raises(ValueError, match="TRADE_ORDER"):
        check_trades([sample_ticket(), sample_ticket()], correct)
    with pytest.raises(ValueError, match="BAD_CAP"):
        check_trades([dict(sample_ticket(), 事前风险元="1000.01")], correct)
    with pytest.raises(ValueError, match="CASH_PRECISION"):
        cents("1.0009")
    assert cents(cash(-3)) == -3 and cents(cash(START)) == START


def test_utf8_reader_and_table_validation(tmp_path):
    (tmp_path / "check.csv").write_bytes(csvbytes([["品种", "规则"], ["黄金", "回踩,突破"]]))
    assert table("check", tmp_path) == [dict(品种="黄金", 规则="回踩,突破")]
    with pytest.raises(ValueError, match="TABLE_WIDTH"):
        csvbytes([["一", "二"], ["一"]])


def test_recompute_first_fit_and_reject_lookahead():
    from swing_base import read

    data = {2023: read(trained_for(2023))}
    assert check_fit(data) == 240
    change = deepcopy(data)
    change[2023]["evaluations"]["one"]["DCE.i"]["pivot"]["trials"]["base"]["annual"]["2023"] = 18200
    with pytest.raises(ValueError, match="LOOKAHEAD"):
        check_fit(change)


def test_table_has_all_names_when_nothing_trades():
    from swing_base import CASES
    from swing_book import Frame, operate, summary

    sample = [
        Frame("2024-01-03", 2024, "DCE.pp2405", {}, {}, {}, False),
        Frame("2024-07-01", 2024, "DCE.pp2409", {}, {}, {}, False),
    ]
    v = summary(operate("DCE.pp", sample, "pivot", "budget"))
    fake = dict(
        metrics={c: v for c in CASES},
        bounds=[],
        gate=dict(strong=False, family=False, nominal=False, pre=False, failed=["sample"]),
    )
    data = {
        q: {
            p: dict(trials={k: fake for k in POOLS[p] + MIX}, controls={k: {"base": v, "stress": v} for k in FIXED})
            for p in PRODUCTS
        }
        for q in SCOPES
    }
    files = totals(dict(results=data))
    assert len(files["summary"]) == 321 and len(files["scenarios"]) == 2881
    for rows in files.values():
        assert csvbytes(rows)
    for p in PRODUCTS:
        assert NAMES[p] and len({label(k) for k in POOLS[p] + MIX}) == 16
    assert len(CORE) == 8 and len(MODE) == 2
