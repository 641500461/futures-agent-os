"""The evidence reader exposes only net amounts derived from execution receipts."""

from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest
import rotation_report as report
from rotation_rules import PRODUCTS, HOG, CU, PP, TIERS, EQUAL, COMMON, market
from rotation_report import terms, names_for, DISPLAY, Records, write, TEMPLATE, path_of
from rotation_walk import MODES


def test_complete_display():
    assert DISPLAY[:3] == (CU, HOG, PP)
    assert set(DISPLAY) == set(PRODUCTS) and len(DISPLAY) == 10
    for p in DISPLAY:
        m = names_for(p)
        assert set(m) >= set(COMMON) | set(MODES)
        assert all(name and explain for name, _, explain in m.values())
        f = terms(p)
        assert len(f["fees"]) == 3 and f["steps"] and f["mult"] == market.costs(p)[0].mult
        assert f["shock"] == (4 if p == "DCE.i" else 2)
    assert TIERS[CU] == EQUAL


def test_ledger_allows_distinct_exit_on_same_day():
    store = Records()
    entry = dict(day=170, contract="DCE.pp2301", side=1, end=88)
    assert store.add(entry) == store.add(dict(entry)) == 0
    assert store.add(dict(entry, end=101)) == 1
    assert store.add(dict(entry, side=-1)) == 2


def test_trace_cash_and_injected_markup(tmp_path):
    q = SimpleNamespace(
        marks=[[50], [-20]],
        trace=[[1, -10, 2, 60, 3], [4, 25, 5, 70, 6]],
        start=1,
        end=6,
        reason="time",
        gap=0,
        margin=200000,
        costs=[[100, 100, 101, 101, 500, 500, 2]],
    )
    v = path_of(SimpleNamespace(leg=q, months=["DCE.pp2501"], side=1, risk=500, reserve=200000))
    assert v["trace"][-1][-1] == 30
    assert sum(v["costs"]["base"]) == 1200
    assert sum(v["costs"]["stress"]) == 2404
    f = tmp_path / "report.html"
    write(f, "<trial>", dict(z="</script>"), False)
    data = f.read_text()
    assert "&lt;trial&gt;" in data and data.count("</script>") == 2 and data.strip().endswith("</html>")
    assert (tmp_path / "overview-result.json").is_file()
    with pytest.raises(ValueError, match="OFFLINE"):
        write(f, "trial", dict(z="https://invalid.example"), True)


def test_script_contains_initialization():
    s = TEMPLATE.read_text()
    assert s.index("function overview()") < s.index("render();\nwindow.addEventListener") < s.rindex("</script>")
    assert s.strip().endswith("</html>") and s.count("<script>") == 1
    js = s.split("<script>")[1].split("</script>")[0]
    if node := shutil.which("node"):
        subprocess.run([node, "--check"], input=js, text=True, check=True, timeout=10)
        subprocess.run(
            [node, "--check", str(Path(report.__file__).with_name("check-rotation.mjs"))], check=True, timeout=10
        )
