from __future__ import annotations

import base64
import gzip
import json

import pytest
from test_ledger import PP, point, WIN
import publish
import study
import check_exports as verify


@pytest.fixture(scope="module")
def export(tmp_path_factory):
    p = tmp_path_factory.mktemp("receipts")
    one = point("2024-01-03")
    two = point("2024-01-05", result=WIN._replace(gross=-11000))
    three = point("2024-01-08", regime=False)
    result = study.compute("known", {PP: [one, two, three]}, with_walk=False, paced=False)
    result.products[PP]["recent"] = result.products[PP]["all"]
    result.products[PP]["walk"] = {"log": [], "metrics": {"base": {}}, "passed": False}
    files = publish.export({"known": result})
    publish.write(files, folder=p)
    publish.write(files, check=True, folder=p)
    return p


def test_export_does_not_invent_a_forward_qualification(export):
    flags = json.loads((export / "review.json").read_text())
    assert not flags["wait_for_forward"] and not flags["model_ready"] and not flags["trading_authority"]
    assert set(flags["products"][PP]) == {"all", "recent", "walk", "new_data_only"}
    assert len(verify.expected_keys()) == 294


def test_reconcile_all_three_exposed_scenarios_in_two_shared_periods(export):
    records = verify.table("summary", export)
    labels = {verify.key_id(r): r for r in records}
    verify.check_stages(verify.table("reasons", export), labels)
    trades = verify.read_trades(verify.table("trades", export))
    assert verify.check_rows(labels, trades) == 12
    with pytest.raises(ValueError, match="SUMMARY_COVERAGE"):
        verify.check_summary(records)


@pytest.mark.parametrize(
    ("key", "incorrect", "error"),
    [
        ("退出时刻", "14:54", "DEADLINE"),
        ("手续费元", "2.01", "RECEIPT_NET"),
        ("入场时刻", "09:17", "RECEIPT_TIME"),
        ("合约", "DCE.pp2401", "RECEIPT_CONTRACT"),
        ("单笔上限元", "199.99", "ORDER_RISK"),
        ("最差入场风险元", "0", "ORDER_RISK"),
    ],
)
def test_independent_receipt_rejection(export, key, incorrect, error):
    item = verify.table("trades", export)[0]
    with pytest.raises(ValueError, match=error):
        verify.receipts({**item, key: incorrect})


def test_offline_embedded_legs_have_no_lookahead_and_close_cash(export):
    page = (export / "report.html").read_text()
    assert "https://" not in page and "{{MODEL}}" not in page
    marker = 'id="compressed">'
    payload = page.split(marker)[1].split("</script>")[0]
    d = json.loads(gzip.decompress(base64.b64decode(payload)))
    base = d["charts"]["known"][PP]["cases"]["base"]
    assert base["trades"] == 2 and base["net"] == -5400 and base["dd"] == 12200
    assert [d["rows"][i][0] for i in base["legs"]] == ["2024-01-03", "2024-01-05"]
    assert d["charts"]["known"][PP]["filters"]["avoided_wins"] == 1


def test_data_errors_do_not_disappear_in_aggregate(export):
    row = verify.table("reasons", export)[0]
    for field, error in (("预定时点", "SIGNAL_BALANCE"), ("超预算", "GATE_BALANCE"), ("完整成交", "FILL_BALANCE")):
        with pytest.raises(ValueError, match=error):
            verify.stage_counts({**row, field: "99"})


def test_existing_report_is_not_overwritten(export):
    with pytest.raises(ValueError, match="UNEXPECTED_OVERWRITE"):
        publish.write({"summary.csv": b"different"}, folder=export)


def test_half_and_cash_rounding():
    assert verify.sem("2026-06-30") == "2026H1" and verify.sem("2026-07-01") == "2026H2"
    assert verify.as_fen("-0.03") == -3 and verify.minutes("22:03") == 63
    with pytest.raises(ValueError, match="BAD_AMOUNT"):
        verify.as_fen("0.001")


def test_attribution_duration_and_risk_causes(export):
    import explain
    from test_ledger import BASE

    timeline = [
        point("2024-01-03"),
        point("2024-01-05", result=WIN._replace(gross=-11000)),
        point("2024-01-08", regime=False),
        point("2024-01-09", gate=BASE._replace(risk=105000, reward=0)),
        point("2024-01-10", gate=BASE._replace(reward=0)),
    ]
    result = study.compute("known", {PP: timeline}, with_walk=False, paced=False)
    v = result.products[PP]["all"]
    trades = verify.read_trades(verify.table("trades", export))["known", PP, "base"]
    record = v["metrics"]["base"]
    n, percentiles, t = explain.risk_on_candidates(PP, timeline, trades, record)
    assert n == 4 and percentiles == [20000, 20000, 105000]
    assert t["risk"] == t["also_no_reward"] == t["reward"] == 1
    assert t["submitted"] == 2
    assert explain.erosion(trades, record)["net"] == 1
    groups = explain.buckets("known", PP, v)
    assert len(groups) == 14 and sum(r[5] for r in groups) == 10
    assert explain.quantify([]) == [None] * 3
    with pytest.raises(ValueError, match="REPORT_COLUMNS"):
        explain.table_text(["品种"], [["聚丙烯", "重复"]])


def test_independent_pass_excludes_false_positives():
    import copy
    from test_study import series
    from ledger import CASES, replay
    from assessment import judge

    tape = series()
    result = judge(PP, tape, {k: replay(tape, k) for k in CASES})
    assert not verify.independent_pass(result)
    corrupted = copy.deepcopy(result)
    corrupted["failed"].remove("direction")
    with pytest.raises(ValueError, match="SCREEN"):
        verify.independent_pass(corrupted)


def test_each_signal_is_identifiable_no_pnl_on_rejections(export):
    from candidate_trace import paired, FIELDS
    from test_ledger import WIN

    rows = [
        point("2024-01-03"),
        point("2024-01-05", result=WIN._replace(gross=-11000)),
        point("2024-01-08", regime=False),
    ]
    result = study.compute("known", {PP: rows}, with_walk=False, paced=False)
    data = [dict(zip(FIELDS, item, strict=True)) for item in paired("known", {PP: rows}, result.public())]
    assert len(data) == 3 and data[-1]["独立终止原因"] == "状态不符" and not data[-1]["共享成交净额元"]
    trades = verify.read_trades(verify.table("trades", export))
    causes = verify.table("reasons", export)
    verify.check_candidates(data, trades, causes)
    with pytest.raises(ValueError, match="NO_FICTIONAL_PNL"):
        verify.check_candidates([*data[:-1], {**data[-1], "独立成交净额元": "0.00"}], trades, causes)
    with pytest.raises(ValueError, match="DUPLICATED_OPPORTUNITY"):
        verify.check_candidates([*data, data[-1]], trades, causes)


def test_blocked_other_market_has_no_future_equity_or_trade():
    from candidate_trace import paired, FIELDS
    from riskbase import LABELS

    a = point()
    b = point(p="DCE.c")._replace(symbol="DCE.c2405")
    data = {PP: [a], "DCE.c": [b]}
    result = study.compute("known", data, with_walk=False, paced=False)
    out = [dict(zip(FIELDS, item, strict=True)) for item in paired("known", data, result.public())]
    assert out[1]["规则"] == LABELS["gap"] and out[1]["共享终止原因"] == "其他信号占用"
    assert not out[1]["共享风险上限元"] and not out[1]["共享成交净额元"]
    assert out[1]["独立成交净额元"] == "68.00"


def test_years_include_idle_days_and_multiple_fills_on_one_day():
    from explain import year_rows

    calendar = {"2021-01-04", "2022-05-05", "2022-12-20"}
    receipt = {"交易日": "2022-05-05", "毛利元": "13", "手续费元": "0.34", "滑点元": "2", "净额元": "10.66"}
    entries = [receipt, receipt]
    metrics = {"annual": {"2021": 0, "2022": 2132}, "counts": {"2021H1": 0, "2021H2": 0, "2022H1": 2, "2022H2": 0}}
    years = year_rows("共享资金", calendar, entries, metrics)
    assert years[0][4:] == [1, 0, 0, "0.00", "0.00", "0.00", "0.00"]
    assert years[1][4:] == [2, 1, 2, "26.00", "0.68", "4.00", "21.32"]
    with pytest.raises(ValueError, match="YEAR_NET"):
        year_rows("共享资金", calendar, [receipt], metrics)
    with pytest.raises(ValueError, match="RECEIPT_CALENDAR"):
        year_rows("共享资金", calendar - {"2022-05-05"}, entries, metrics)
