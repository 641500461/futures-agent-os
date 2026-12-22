"""Offline presentation fixtures, never used as market evidence."""

from datetime import date, timedelta
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from intervals import Leg
import reporting as rep
from signals import BOOK
from pack import evaluate, unpack


def sample(monkeypatch):
    info = {k: {} for k in rep.SPLITS}
    labels = {k: {} for k in ("test", "seen")}
    stocks = {k: {} for k in rep.SPLITS}
    for z, p in enumerate(rep.PRODUCTS):
        code = "trend"
        candidates = ["opening", "on_week", "trend"]
        sources = {name: dict(code=name, pass_screen=False) for name in candidates}
        quality = dict(days=1, minutes=0, full_days=0, daily_context=1, broken_links=0, irregular_nights=0)
        info["fit"][p] = dict(
            leaders={BOOK[x].group: sources[x] for x in candidates},
            walk=[],
            compared=3,
            source_ok=True,
            qualified=0,
            quality=quality,
        )
        info["check"][p] = dict(choice=code, screen=sources, qualified=False, source_ok=True, quality=quality)
        for k in ("fit", "check"):
            stocks[k][p] = {x: {"base": {"net": -100 - z}} for x in candidates}
        for stage, count, delivery in [
            ("test", 359, "605" if p == "CZCE.CF" else "2605"),
            ("seen", 118, "701" if p == "CZCE.CF" else "2701"),
        ]:
            start = date.fromisoformat(rep.SPLITS[stage][0])
            records = []
            for j in range(count):
                d = (start + timedelta(days=j * 3 // 2)).isoformat()
                amount = (j % 4 - 1) * 500 * (z + 1)
                leg = Leg(amount, 300, 300, 500, 500, 300, 500, 200, 200, 0, 0, 0, 0, min(0, amount) - 100, 5000, 0)
                values = ["unresolved"] * 4 if z == 9 and j == 1 else [leg] * 4
                records.append([d, p + delivery, 1, 31, "+" if j % 4 == 0 else "0", {"SW": values}])
            receipt = dict(signals=[code], records=records)
            labels[stage][p] = receipt
            _, results = evaluate(p, unpack(p, receipt), code, True)
            stocks[stage][p] = {code: {k: v.metrics for k, v in results.items()}}
            info[stage][p] = dict(choice=code, passed=False, failed=["development"], bounds=[], quality=quality)
    monkeypatch.setattr(rep, "read", lambda path: {"items": info[path.name.split(".")[0]]})
    monkeypatch.setattr(rep, "metrics", lambda s: stocks[s])
    monkeypatch.setattr(rep, "read_package", lambda s: {"receipts": labels[s]})
    return rep.build()


def test_presentation(monkeypatch, tmp_path):
    data, history, stocks = sample(monkeypatch)
    data["overview"] = rep.overview(data)
    md = rep.markdown(data, history, stocks)
    assert "0/10" in md and "中断" in md
    assert all(n in md for n in rep.NAMES.values())
    html = rep.render(data)
    assert "<script src=" not in html and "@@REPORT@@" not in html
    payload = json.loads(html.split('id="payload">')[1].split("</script>")[0])
    assert payload["overview"] == data["overview"]
    assert len(payload["instruments"]) == 10
    out = tmp_path / "fixture.html"
    out.write_text(html)
    if shutil.which("node"):
        proc = subprocess.run(
            ["node", str(Path(__file__).with_name("check-report.mjs")), str(out)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr[:900]
        assert "OK 120" in proc.stdout


def test_no_cash_inference_after_interruption():
    assert rep.reason(dict(valid=False)) == "退出路径中断"
    assert rep.reason(dict(valid=True, trades=0)) == "无成交样本"
    assert rep.reason(dict(valid=True, trades=2, gross=-5)) == "未扣费已无盈利"
    assert rep.reason(dict(valid=True, trades=2, gross=15, fees=19)) == "无法覆盖手续费"
    assert rep.reason(dict(valid=True, trades=2, gross=25, fees=19, net=-5)) == "再扣滑点后无盈利"
    assert rep.money(None) == "中断"
    assert rep.cash(None) == ""
    assert rep.cash(-133) == "-1.33"
    assert rep.csv_text(["标签"], [["含,号"]]) == '\ufeff标签\n"含,号"\n'
    with pytest.raises(ValueError, match="REPORT_DISAGREEMENT"):
        rec = dict(signals=["trend"], records=[["2026-05-01", "DCE.m2609", 1, 0, "0", {}]])
        rep.series("DCE.m", rec, "trend", {"base": {}})
