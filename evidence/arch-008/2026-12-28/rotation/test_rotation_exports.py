import csv

import pytest

from rotation_exports import Tables, SCHEMA, GROUPS, inventory, title, flags
from rotation_rules import CU, DAYS


def test_schema_requires_explicit_width_and_labels():
    t = Tables()
    assert len(SCHEMA) == 24
    assert len(GROUPS) == 3
    assert all(len(v.split()) == len(set(v.split())) for v in SCHEMA.values())
    with pytest.raises(ValueError, match="WIDTH"):
        t.put("coverage", "cu", 0)


def test_invalid_data_at_start_is_explicit():
    t = Tables()
    z = dict(am=0, net=0, move20=0, week=0, strong=False, level=0, swing=0, first=False, breakout=0, narrow=False)
    rows = [dict(day=DAYS[i], markets={CU: "warm" if i == 0 else dict(facts=z, events=[])}) for i in range(2)]
    coverage = dict(main_days=2, ready=1, main_5m=186, main_bars=62, decisions=0)
    inventory(t, rows, CU, {CU: coverage})
    line = list(csv.reader(t.buffers["triggers"].getvalue().splitlines()))[1]
    assert line[2] == DAYS[0] and line[5] == "预热"


def test_reports_keep_budget_context():
    assert title(CU, dict(key="B1", tier=5000)) == ("沪铜", CU, "B1-5000", "收缩突破再回踩", "0.50%", 5000)
    assert title(CU, dict(key="peers", tier=None))[3] == "其他九品种逐年选择"
    assert flags(dict(prior_economic=True, strict_economic=False, full=False, failed=["both"])) == [
        1,
        0,
        0,
        "先去最好一年再去三笔未过",
    ]
