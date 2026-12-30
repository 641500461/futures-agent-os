"""Reconcile saved public research evidence including strict and deliberately negative controls."""

from collections import Counter
import csv
from fractions import Fraction
from functools import lru_cache

import pytest
from quality_rules import (
    HERE,
    PREV,
    BOTH,
    STARTS,
    START,
    FIRST,
    YEARS,
    DAYS,
    PRODUCTS,
    TIERS,
    REGISTRY,
    REFERENCE,
    PRIMARY,
    ACCESS,
    ADDITIONS,
    SPECS,
    FOCUS,
    PAIRS,
    CASES,
    PP,
    HOG,
    CU,
    CF,
    read,
    build,
)
from quality_book import operate
from quality_rules import ss
from quality_follow import WATCH
from quality_timing import contributions
from quality_reference import replay, rank
from size_book import operate as original


@pytest.fixture(scope="module")
def panel():
    return build()


@pytest.fixture(scope="module")
def cash():
    return read(HERE / "cash.json.gz")


@pytest.fixture(scope="module")
def report():
    return read(HERE / "overview-result.json")


def test_archive_only_no_new_signal_universe(panel):
    assert len(DAYS) == 1446 and DAYS[0] == "2021-01-04" and DAYS[-1] == "2026-12-21"
    assert DAYS[FIRST[2023]] == "2023-01-03"
    assert [panel.coverage[p]["signals"] for p in PRODUCTS] == [46, 90, 64, 121, 56]
    assert len(panel.terms) == 377 and all(s in panel.quotes for s in panel.terms)
    assert all(v.direction in (-1, 1) and v.distance >= 0 and v.friction > 0 for v in panel.terms.values())
    assert {s.k for i in panel.agenda(REFERENCE).values() for s in i} == {"AV", "CA", "HS", "FL", "YT"}


@pytest.mark.parametrize("year", STARTS)
def test_known_cash_controls(cash, year):
    p = cash[str(year)]
    assert p["totals"]["books"] == len(SPECS) * len(CASES) == 2500 and p["totals"]["previous"] == 160
    assert len(p["paired"]) == len(PAIRS) == 265
    for case, v in p["scores"][REFERENCE].items():
        assert v == read_old()[REFERENCE]["metrics" if year == 2021 else "recent"][case]
    for name, a in p["scores"].items():
        for c, m in a.items():
            assert m["over_cap"] == m["margin_days"] == 0
            assert m["net"] == m["gross"] - m["fee"] - m["slip"] - m["penalty"] == sum(m["annual"].values())
            assert m["trades"] == sum(m["counts"].values()) <= m["lots"] <= 5 * m["trades"]
            assert m["day"]["trades"] == m["swing"]["trades"] == 0
            if c == "partial":
                assert m["trades"] == m["lots"]
        assert a["supp_delay"] == a["stress"]


@lru_cache(maxsize=1)
def read_old():
    return read(PREV / "evaluation.json.gz")["accounts"]


@pytest.mark.parametrize(
    "name", [REFERENCE, PRIMARY, "pp.local", "pp.trend", "single.normal", "opposite.normal", "shared.normal"]
)
def test_account_rebuild(panel, name):
    for y in STARTS:
        for c in BOTH:
            b = operate(panel, name, c, y)
            policy = {k: name for k in YEARS if k >= y}
            net, orders, extra = replay(panel, policy, c)
            assert b.net == net[FIRST[y] :] and b.cash == START + sum(net)
            assert [(v.s.key, v.n, v.pnl, v.risk, v.held) for v in orders] == [
                (t.signal.key, t.quantity, t.priced.net, t.risk, t.reserve) for t in b.orders
            ]
            assert all(b.shared[k] == u for k, u in extra.items())


def test_fixed_opportunities_and_charges(panel):
    ref = original(panel, REFERENCE, "stress")
    b = operate(panel, PRIMARY, "stress")
    assert [t.signal.key for t in b.orders] == [t.signal.key for t in ref.orders]
    assert b.flow == Counter(signals=377, trades=172, held=159, budget=13, competing=26, band=7)
    increments = Counter()
    for u, t in zip(ref.orders, b.orders, strict=True):
        assert t.leg.start == u.leg.start and t.leg.end == u.leg.end
        if t.quantity == 1:
            assert u.priced == t.priced
            continue
        assert t.signal.p == PP and t.quantity <= 5
        added = t.quantity - 1
        incremental_slip = sum(t.priced[2:4]) - sum(u.priced[2:4])
        assert incremental_slip == added * 6 * t.signal.tick
        assert t.risk + 2 * added * t.signal.tick <= TIERS[PP] * min(START, t.before) // 1_000_000
        increments.update(
            lots=added,
            fee=sum(t.priced[:2]) - sum(u.priced[:2]),
            slip=incremental_slip,
            net=t.priced.net - u.priced.net,
        )
    assert increments == dict(lots=66, fee=26400, slip=198000, net=980600)
    assert b.cash - ref.cash == increments["net"]


def test_first_lot_only_and_clock_controls(panel):
    for y in STARTS:
        b = operate(panel, REFERENCE, "stress", y)
        for n in (PRIMARY, "pp.local", "pp.trend"):
            z = operate(panel, n, "partial", y)
            assert b.net == z.net and all(v.quantity == 1 for v in z.orders)
            assert all(v.leg.start > ss.minute(DAYS[v.signal.i], v.signal.cut) for v in z.orders)
    b = operate(panel, PRIMARY, "stress")
    t = next(v for v in b.orders if v.signal.p == PP and v.quantity > 1)
    changed = operate(panel, PRIMARY, "stress", omit=t.signal.key)
    assert b.net[: t.begin] == changed.net[: t.begin] and changed.flow["miss"] == 1


def test_product_earnings_must_be_booked(panel):
    for y in STARTS:
        for c in BOTH:
            b = operate(panel, "pp.local", c, y)
            pp = 0
            prior = -1
            for t in b.orders:
                assert t.begin > prior
                if t.quantity > 1:
                    assert t.signal.p == PP and pp >= t.risk - t.signal.risk
                if t.signal.p == PP:
                    pp += t.priced.net
                prior = t.end
            assert (b.net == operate(panel, PRIMARY, c, y).net) == (y == 2021)


def test_provenance_and_selection(cash):
    f = read(HERE / "funding.json.gz")
    assert f["audit"] == dict(ledgers=500, dates=601750, trades=53956)
    track = read(HERE / "selection.json.gz")
    assert track["walk"]["picks"] == {
        "2023": "light.cost",
        "2024": "light.duo",
        "2025": "pp.earned",
        "2026": "pp.earned",
    }
    for y, v in track["training"].items():
        assert all(max(z["annual"]) < y for a in v.values() for z in a.values())
        assert track["ranking"][y] == rank(v)
        for n, a in v.items():
            for c, s in a.items():
                assert s["net"] == sum(cash["2021"]["daily"][n][c]["net"][: FIRST[int(y)]])
    for n in (REFERENCE, PRIMARY):
        for c in (*BOTH, "combined"):
            assert track[n][c]["net"] == cash["2023"]["scores"][n][c]["net"]


def test_calibration_and_pair_gate():
    a = read(HERE / "evaluation.json.gz")
    changes = read(HERE / "comparison.json.gz")
    assert len(a["accounts"]) == 125 and a["family"] == 1390 and a["contrast_family"] == 2234
    assert changes["unique"] == 69
    assert sum(v["gate"]["cost_and_tail"] for v in a["accounts"].values()) == 82
    assert set(changes["groups"]["pool"]["joint"]) == {"pp.local", "pp.trend"}
    assert not any(r["gate"]["full"] for r in a["accounts"].values())
    assert not any(v["complete"] for v in changes["tests"].values())
    for v in a["accounts"].values():
        for f in ("bounds", "recent_bounds"):
            for s in v[f].values():
                assert not s or [z["width"] for z in s] == [10, 20, 40]
                assert all(z["draws"] == 200000 and z["low"] >= z["corrected"] >= z["joint"] for z in s)
    for key, r in changes["comparisons"].items():
        assert len(r["periods"]) == 4
        for pair in r["periods"].values():
            assert sum(pair["markets"].values()) == pair["delta"]
    assert changes["comparisons"][REFERENCE + ">" + PRIMARY]["periods"]["2023_stress"]["dd_points"] == 0.00099


def test_mixed_scenarios_and_product_absence():
    m = read(HERE / "execution.json.gz")
    add = read(HERE / "follow-execution.json.gz")
    r = read(HERE / "stability.json.gz")
    assert set(r) == set(FOCUS)
    for y in ("2021", "2023"):
        z = {**m[y], **add[y]}
        assert set(z) == set(WATCH)
        for v in z.values():
            paths = v["paths"]
            assert len(paths) == 1024
            assert sum(t[0] > 0 for t in paths) == v["net"]["positive"]
            assert sum(t[5] > 0 for t in paths) == v["counts_tail"]["joint_paths"]
        assert all(b[0] > a[0] for b, a in zip(z[PRIMARY]["paths"], z[REFERENCE]["paths"], strict=True))
        assert r[PRIMARY][y]["absent"][PP][:4] == r[REFERENCE][y]["absent"][PP][:4]
        assert HOG in r[PRIMARY][y]["absent"] and len(r[PRIMARY][y]["tickets"]) == r[PRIMARY][y]["main"][1]


def test_windows_are_matched_and_no_extrapolation():
    daily = read(HERE / "full-windows.json.gz")
    observed = read(HERE / "stress-windows.json.gz")
    assert len(daily) == 36 and len(observed) == 8
    for n, v in observed.items():
        assert len(v["values"]) == 9
        assert v["values"]["stress"] == [w[2] for w in daily[n]["stress"]["paths"]]
        assert len(v["skips"]) == 1195
        for y in STARTS:
            for k, series in v["values"].items():
                summary = v["results"][str(y)][k]
                scope = series[FIRST[y] :]
                assert summary["minimum"] == min(scope)
                assert summary["n"] == len(scope) == 1195 - FIRST[y]
                assert summary["negative"] == sum(t < 0 for t in scope)
    assert observed[PRIMARY]["results"]["2021"]["stress"]["minimum"] == 13528
    assert observed[PRIMARY]["results"]["2021"]["plus10_stress"]["negative"] == 210
    assert observed[PRIMARY]["results"]["2021"]["extra_tick_fixed"]["negative"] == 6
    assert observed[PRIMARY]["results"]["2021"]["without_hog"]["negative"] == 220


def test_timing_exact_attribution():
    z = read(HERE / "timing.json.gz")
    for n in (REFERENCE, PRIMARY):
        for item in z[n].values():
            for case, metric in item["effects"].items():
                assert len(item["masks"][case]) == 32
                check = contributions(item["masks"][case])
                assert (
                    sum(Fraction(*v["exact"]) for v in metric["effects"].values()) == check["total"] == metric["total"]
                )
                assert metric["on"] - metric["off"] == metric["total"]
    severe = z[PRIMARY]["plus10_stress"]
    assert severe["calendar"]["common"] == ["2024-09-19", "2024-11-20"]
    assert len(severe["calendar"]["separate"]) == 1
    assert severe["effects"]["losses"]["effects"][CU]["restored"] == -166
    assert severe["effects"]["losses"]["effects"][HOG]["restored"] == -165


def test_access_extension_stays_separate():
    e = read(HERE / "access-results.json.gz")
    assert len(ADDITIONS) == 13 and len(REGISTRY) == 138
    assert set(e["accounts"]) == set(ACCESS["controls"]) | set(ADDITIONS)
    assert e["audit"] == dict(ledgers=52, dates=62582, trades=8190)
    assert len(e["changes"]) == 46
    assert not any(v["gate"]["full"] for v in e["accounts"].values())
    d = e["changes"]["noPP.one>" + PRIMARY]["periods"]
    assert (d["2021_stress"]["delta"], d["2023_stress"]["delta"]) == (-137426, 1087382)
    p = e["changes"][PRIMARY + ">shared.normal"]["periods"]
    assert p["2023_stress"]["delta"] == 36618 and p["2023_stress"]["dd"] == 101000
    assert not any(v["metrics"] for k, v in e["changes"].items() if k.startswith(REFERENCE + ">"))


def test_ui_details(report):
    assert report["mode"] == "pure_script" and not report["promotion"] and not report["schedule_change"]
    assert len(report["accounts"]) == 88
    v = report["accounts"][PRIMARY]["periods"]["2021_stress"]
    assert list(v["counts"].values()) == [20, 37, 31, 26, 30, 28]
    assert list(v["by_year"].values()) == [20, 43, 34, 48, 65, 28]
    assert v["products"][CF]["n"] == 63
    t = next(report["tickets"][i] for i, *_ in v["fills"] if report["days"][report["tickets"][i]["i"]] == "2024-07-17")
    assert t["p"] == CU and t["net"] == 1752296 and t["delays"][1][2:] == ["shield", 58208]
    for p in PRODUCTS:
        data = read(HERE / "products" / (p + "-result.json"))
        assert len(data["accounts"]) == 10 and data["market"] == p and not data["promotion"]


@pytest.mark.parametrize(
    "file,count",
    [
        ("summary", 552),
        ("annual", 2760),
        ("allocation", 1960),
        ("screen", 138),
        ("scenarios", 5520),
        ("pairs", 1244),
        ("timing", 30),
        ("access", 34),
        ("access-windows", 170),
        ("stress-windows", 144),
        ("full-windows", 72),
        ("orders", 18247),
        ("without", 360),
        ("attribution", 1060),
        ("stability", 98),
        ("funding", 288),
    ],
)
def test_export_width_and_counts(file, count):
    with (HERE / (file + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert len(rows) == count + 1 and len(set(rows[0])) == len(rows[0])
    assert all(len(row) == len(rows[0]) for row in rows)
