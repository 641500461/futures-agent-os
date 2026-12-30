"""Stage and audit integration using deliberately artificial interval outcomes only."""

from datetime import UTC, datetime, date, timedelta

import pytest

from audit_report import summarize
from collect import chunks
from intervals import Leg
from pack import KEYS, PHASES
from screening import compute, pool
from signals import BOOK
from sources import PRODUCTS, SPLITS
from spotcheck import SAMPLE


def fixture(stage, earlier, time):
    codes = pool(stage, earlier)
    receipts = {}
    start, end = map(date.fromisoformat, SPLITS[stage])
    length = 32
    dates = [(start + timedelta(days=(end - start).days * i // (length - 1))).isoformat() for i in range(length)]
    req = Leg(800, 101, 101, 201, 201, 101, 201, 100, 100, 0, 0, 0, 0, -100, 3000, 0)
    for p in PRODUCTS:
        sym = p + ("605" if p == "CZCE.CF" else "2605")
        rows = []
        for d in dates:
            bucket = {h: [req] * 4 for h in PHASES}
            rows.append([d, sym, 1, (1 << len(KEYS)) - 1, "+" * len(codes[p]), bucket])
        receipts[p] = dict(
            signals=codes[p],
            records=rows,
            quality=dict(days=length, full_days=length, daily_context=length, broken_links=0, irregular_nights=0),
        )
    return dict(
        receipts=receipts,
        collection={"runs": [dict(first=dates[0], last=dates[-1], wall=1, finished=time.isoformat())]},
    )


def test_chronological_selection_all_products():
    earlier = None
    frozen = None
    for index, stage in enumerate(SPLITS):
        moment = datetime(2026, 12, 22, 8, 0, 0, tzinfo=UTC) + timedelta(seconds=index * 60)
        data = fixture(stage, earlier, moment)
        result, details = compute(stage, data, earlier)
        assert list(result) == list(PRODUCTS)
        if stage == "fit":
            assert sum(v["compared"] for v in result.values()) == 330
            assert all(len(v["leaders"]) == 3 for v in result.values())
        elif stage == "check":
            assert sum(len(c) for c in details.values()) == 30
            frozen = {p: v["choice"] for p, v in result.items()}
        else:
            assert {p: v["choice"] for p, v in result.items()} == frozen
            assert all(len(v) == 1 for v in details.values())
            for p, v in result.items():
                assert len(v["bounds"]) == (2 if stage == "test" else 0)
                if stage == "test":
                    # The deliberately symmetric long and short projections are identical.
                    assert not v["passed"] and "opposite" in v["failed"]
            data["receipts"][PRODUCTS[0]]["signals"].append("extra")
            with pytest.raises(ValueError, match="UNREGISTERED"):
                compute(stage, data, earlier)
        earlier = dict(items=result, stage=stage, at=(moment + timedelta(seconds=1)).isoformat())
    assert all(c in BOOK for c in frozen.values())


def test_chunks_include_last_date_and_no_backfill():
    rows = [(date(2023, 12, 29) + timedelta(days=i), None, None) for i in range(375)]
    groups = chunks(rows, "check")
    assert rows[groups[0][0]][0] == date(2024, 1, 1)
    assert rows[groups[-1][1]][0] == date(2025, 1, 1)
    assert sum(hi - lo for lo, hi in groups) == 366 and all(hi - lo <= 17 for lo, hi in groups)


def test_all_audit_dates_and_counts_are_required():
    inputs = [
        dict(
            stage=k,
            day=d,
            checks={
                p: dict(minutes=30, m5_count=6, m15_count=2, day_count=1, prior_checks=6, weekly_checks=1, intervals=4)
                for p in names
            },
        )
        for k, dates in SAMPLE.items()
        for d, names in dates.items()
    ]
    totals, rows = summarize(inputs)
    assert totals["minutes"] == sum(r[3] for r in rows)
    with pytest.raises(ValueError, match="SAMPLE_ORDER"):
        summarize(inputs[:-1])
    inputs[0]["checks"]["SHFE.au"]["weekly_checks"] = 0
    with pytest.raises(ValueError, match="DAILY_WEEKLY_COUNT"):
        summarize(inputs)
    inputs[0]["checks"]["SHFE.au"]["weekly_checks"] = 1
    inputs[0]["checks"]["SHFE.au"]["m5_count"] -= 1
    with pytest.raises(ValueError, match="NATIVE_COUNT"):
        summarize(inputs)


def test_yearly_views_do_not_merge_seen_history(monkeypatch):
    import audit_report as report

    def records(stage):
        yy = {"fit": {"2021": 100}, "check": {"2024": 200}, "test": {"2025": 300, "2026": 400}, "seen": {"2026": 500}}
        x = dict(valid=True, annual=yy[stage], gross=500, fees=200, net=150)
        return {p: {"trend": {"base": x, "stress": x, "combined": x}} for p in PRODUCTS}

    monkeypatch.setattr(report, "metrics", records)
    monkeypatch.setattr(report, "read", lambda _: {"items": {p: {"choice": "trend", "walk": []} for p in PRODUCTS}})
    headings = report.annual_tables()
    assert "|—|—|+1.00|—|—|+2.00|+3.00|+4.00|+5.00|" in headings[5]
    assert "10|10|10|10|10|10|10|" in headings[2]


def test_market_gaps_use_previous_contract_for_overnight_decision():
    from audit_report import coverage

    r = {
        "signals": ["on_week", "opening"],
        "records": [
            ["2025-05-05", "DCE.m2505", 1, 31, "+0", {}],
            [
                "2025-05-06",
                "DCE.m2509",
                1,
                31,
                "0-",
                {"ON": ["unresolved", "unresolved", "unfilled", "budget"], "A": ["unresolved", "unresolved", [], []]},
            ],
        ],
    }
    stats = coverage({"DCE.m": r})
    assert stats["counts"] == dict(unresolved=4, direction_matches=2, unfilled=1, budget=1, priced=2)
    assert stats["gaps"][0] == ["DCE.m2505", "2025-05-05", "2025-05-06", "ON", True, 1]


def test_fee_table_uses_current_cost_proxy_and_both_historical_tick_changes():
    from audit_report import fee_table

    rows = fee_table()[-1]
    assert len(rows.splitlines()) == 12 and rows.count("→") == 2
    assert "50.00 → 20.00|20.00 元|0.00 元|20.00 元|20.00 元" in rows
    assert "20.00 → 10.00|2.50 元" in rows
    assert "万分之0.5|万分之1|万分之1|万分之0.5" in rows


def test_group_report_requires_previous_qualification(monkeypatch):
    import audit_report as report

    codes = ("opening", "on_drive", "trend")
    leads = {BOOK[c].group: {"code": c} for c in codes}
    data = dict(valid=True, gross=600, fees=100, net=300)
    proposal = {c: dict(base=data, stress=data) for c in codes}
    fit = dict(source_ok=True, leaders=leads, screen={c: {"pass_screen": c != "trend"} for c in codes})
    check = dict(source_ok=True, screen={c: {"pass_screen": True} for c in codes}, choice="opening", qualified=True)
    monkeypatch.setattr(report, "PRODUCTS", ("DCE.c",))
    monkeypatch.setattr(report, "metrics", lambda s: {"DCE.c": proposal})
    monkeypatch.setattr(
        report, "read", lambda path: {"items": {"DCE.c": fit if path.name.startswith("fit") else check}}
    )
    rows = report.group_screens()
    assert "|筛选期|跨日|1|1|1|1|1|1|0|" in rows[2]
    assert "|日内|玉米|玉米|" in rows[-1] and "|隔夜|玉米|无|" in rows[-1] and "|跨日|无|无|" in rows[-1]


def test_budget_follow_up_never_promotes_diagnostics(monkeypatch):
    import audit_report as report
    from control import veto
    from pack import unpack, evaluate

    p = "DCE.c"
    leg = Leg(7000, 300, 300, 500, 500, 300, 300, 200, 200, 0, 0, 0, 0, -200, 150000, 0)
    src = dict(
        signals=["trend"],
        records=[[d, "DCE.c2505", 1, 31, "+", {"SW": [leg] * 4}] for d in ("2025-03-05", "2025-03-06")],
    )
    data = unpack(p, src)
    choices = {p: dict(qualified=True, choice="trend"), "DCE.pp": dict(qualified=False, choice="trend")}
    results = evaluate(p, data, "trend")[1]["base"].metrics
    after = veto(p, data, "trend")
    monkeypatch.setattr(report, "PRODUCTS", tuple(choices))
    monkeypatch.setattr(report, "read_package", lambda s: {"receipts": {p: src}})
    monkeypatch.setattr(report, "metrics", lambda s: {p: {"trend": {"base": results}}})
    lines = report.other_budget(choices, {"seen": {p: {"budget": after}}})
    assert lines[-1].count("|玉米|1|") == 2 and "聚丙烯" not in lines[-1]
    assert after["trades"] == 0 and after["net"] == 0
    with pytest.raises(ValueError, match="BUDGET_REPLAY"):
        report.other_budget(choices, {"seen": {p: {"budget": {}}}})
