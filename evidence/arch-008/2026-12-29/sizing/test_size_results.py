"""Frozen family, account restarts, adverse execution calendars and standalone artifact contracts."""

from collections import Counter
import csv
from functools import lru_cache
from itertools import product
import pytest

from size_rules import HERE, STARTS, DAYS, BOTH, CASES, PRODUCTS, HOG, PAIRS, SPECS, SECOND, ALL, build, read
from size_book import operate
from size_eval import CASH, RESULT, PAIR, FAMILY, CONTRASTS, evaluate_gate
from size_reference import REF, WALK, UNIVERSE, STYLES, rank, replay, stats
from size_output import PREFERRED, FOCUS
import size_challenge as challenge
import size_guard as guard
import size_exposure as exposure


@lru_cache(maxsize=None)
def load(path):
    return read(path)


@lru_cache(maxsize=1)
def market():
    return build()


def test_no_primary_or_secondary_account_was_hidden():
    a = load(RESULT)["accounts"]
    b = load(guard.OUTPUT)["accounts"]
    assert set(a) == set(SPECS) and set(b) == set(SECOND)
    assert len(PAIRS) == 291 and len(guard.PAIRS) == 46
    assert FAMILY == 1108 and CONTRASTS == 1612
    assert guard.STATS["levels"] == FAMILY + 32 and guard.STATS["contrasts"] == CONTRASTS + 92
    assert sum(t["gate"]["cost_and_tail"] for t in a.values()) == 22
    assert sum(t["gate"]["cost_and_tail"] for t in b.values()) == 13
    assert not any(t["gate"]["full"] for t in (*a.values(), *b.values()))
    assert [
        n for n, v in a.items() if v["gate"]["cost_and_tail"] and 270 <= v["metrics"]["stress"]["trades"] <= 330
    ] == [PREFERRED]
    assert all(
        n in ("end.two", "end.three", "noon.two", "flow.two", "open.two", "open.three")
        for n, v in b.items()
        if v["gate"]["cost_and_tail"] and 270 <= v["metrics"]["stress"]["trades"] <= 330
    )


@pytest.mark.parametrize("group", ["primary", "secondary"])
def test_unchanged_screen_and_calendar_bounds(group):
    rows = load(RESULT if group == "primary" else guard.OUTPUT)["accounts"]
    for name, row in rows.items():
        assert evaluate_gate(row) == row["gate"]
        for key, bound_key in (("metrics", "bounds"), ("recent", "recent_bounds")):
            assert set(row[key]) == set(CASES)
            for cost, metric in row[key].items():
                assert metric["over_cap"] == 0 and metric["margin_days"] == 0
                assert metric["net"] == metric["gross"] - metric["fee"] - metric["slip"] - metric["penalty"]
                assert metric["peak_risk"] <= 500000
                assert metric["signals"] * 2 == sum(metric["flow"].values())
                assert sum(metric[n]["trades"] for n in ("core", "swing", "day")) == metric["trades"]
                assert sum(metric["counts"].values()) == metric["trades"]
                if cost in BOTH:
                    blocks = row[bound_key][cost]
                    assert bool(blocks) == (metric["net"] > 0)
                    if blocks:
                        assert [t["width"] for t in blocks] == [10, 20, 40]
                        assert all(t["joint"] <= t["corrected"] <= t["low"] and t["draws"] == 200000 for t in blocks)
            if row["gate"]["cost_and_tail"]:
                for check in ("impact", "partial", "supp_delay"):
                    assert row[key][check]["net"] > 0 and not row[key][check]["cohort_over"]


@pytest.mark.parametrize("y,c", product(STARTS, BOTH))
def test_cash_and_contrasts(y, c):
    y = str(y)
    x = load(CASH)[y]
    z = load(guard.OUTPUT)
    assert x["totals"]["previous"] == 34 and x["totals"]["books"] == 3080
    paths = {**x["daily"], **z["daily"][y]}
    links = {**load(PAIR)[y], **z["pairs"][y]}
    assert len(links) == 337 and set(paths) == set(ALL)
    for row in links.values():
        v = row[c]
        source = paths[row["from"]][c]["net"]
        target = paths[row["to"]][c]["net"]
        assert len(source) == len(target) == (1446 if y == "2021" else 961)
        assert v["delta"] == sum(target) - sum(source) == sum(v["annual"].values()) == v["gross"] - v["costs"]
        m = v["change"]
        assert v["delta"] == m["extra"] - m["lost"] + m["repriced"]
        assert (v["delta"] > 0) == bool(v["bounds"])


def test_not_a_headline_only_gain():
    effect = load(PAIR)["2021"]["base.dynamic>end.dynamic"]["stress"]
    assert effect["delta"] == 541722 and effect["trades"] == 38
    assert effect["ex3"] < 0 and effect["after_year"] < 0
    assert effect["change"]["added"] == 41 and effect["change"]["dropped"] == 3
    assert all(k["low"] < 0 for k in effect["bounds"])
    samples = load(RESULT)["accounts"]
    assert samples["flow.dynamic"]["metrics"]["stress"]["day"]["net"] < 0
    assert all(samples[p + ".intra.dynamic"]["metrics"]["stress"]["net"] < 0 for p in PRODUCTS)


def test_mixed_calendars_hand_identity_partial_days():
    x = market()
    for n in ("base.dynamic", "end.dynamic", "end.three"):
        for code, case in ((0, "stress"), (1, "combined")):
            b = operate(x, n, "stress", mix=bytes([code] * len(DAYS)), audit=False)
            c = operate(x, n, case)
            assert b.net == c.net and b.orders == c.orders
        missed = operate(x, n, "stress", mix=bytes([2] * len(DAYS)), audit=False)
        assert sum(missed.net) == len(missed.orders) == 0 and missed.flow["miss"] > 0
        window = operate(x, n, "stress", span=(0, 252), audit=False)
        assert len(window.days) == 252 and all(t.begin < 252 for t in window.orders)
        full = operate(x, n, "stress")
        assert window.net == full.net[:252]


@pytest.mark.parametrize("year", STARTS)
def test_misses_and_restarts(year):
    y = str(year)
    data = {**load(challenge.OUTPUT), **load(guard.WINDOW)}
    mixed = {**load(challenge.MIXED)[y], **load(guard.MIXED)[y]}
    assert set(data) == set(mixed) == set(FOCUS)
    for name, obs in data.items():
        assert obs[y]["main"][1] == len(obs[y]["tickets"])
        assert len(obs[y]["absent"]) == 5
        assert obs[y]["influence"] == challenge.describe([s[4] for s in obs[y]["tickets"]])
        paths = mixed[name]["paths"]
        assert len(paths) == 1024 and mixed[name]["net"] == challenge.describe([q[0] for q in paths])
        for c in BOTH:
            for w in (126, 252):
                windows = obs[c]["windows"][str(w)]["cases"]
                assert windows[0][0] == 0 and windows[-1][0] + w == len(DAYS)
                assert [r[0] for r in windows] == challenge.windows(w)
    n = "end.dynamic"
    test = next(challenge.random_calendars())
    b = operate(market(), n, "stress", year, mix=test, audit=False)
    assert mixed[n]["paths"][0] == challenge.path_metrics(b)
    assert data[n][y]["absent"][HOG][0] > 0


def test_larger_margin_may_reduce_lots_and_free_slots():
    a = load(REF)
    assert a["audit"] == {"ledgers": 616, "trades": 96846, "dates": 741356}
    x = a["results"]["2021"]["base.reserve"]["stress"]
    assert x["base"]["lots"] > x["x20"]["lots"]
    assert x["base"]["trades"] < x["x20"]["trades"]
    z = a["results"]["2021"]["end.dynamic"]["stress"]
    assert z["x20"]["peak_margin_bound"] == 2 * z["base"]["peak_margin_bound"]
    assert z["base"]["net"] == z["x20"]["net"] and z["base"]["twice_vs_floor"] > 0


@pytest.mark.parametrize("style", STYLES)
def test_choices_only_use_earlier_years(style):
    choice = load(WALK)
    out = choice["result"][style]
    for y, rows in choice["trained"].items():
        assert sorted(rows) == UNIVERSE and len(rows) == 48
        assert all(max(q[c]["annual"]) < y for q in rows.values() for c in BOTH)
        assert out["ranking"][y] == rank(rows, style)
        assert out["picks"][y] == (rank(rows, style) or [None])[0]
    for c in (*BOTH, "combined"):
        net, trades, funding = replay(market(), {int(k): v for k, v in out["picks"].items()}, c)
        for k, v in {**stats(net, trades, 2023, 2026), **funding}.items():
            assert out[c][k] == v


def test_random_exposure_is_not_an_additional_optimization():
    audit = load(exposure.OUT)
    for y, items in audit.items():
        assert list(sorted(items)) == sorted(exposure.RUNS)
        scenarios = {**load(challenge.MIXED)[y], **load(guard.MIXED)[y]}
        for n, q in items.items():
            count = q["count"]
            assert count["any_breach"] <= sum(q["events"].values())
            assert count["near"] == sum(
                45 * (2027 - int(y)) <= v[1] <= 55 * (2027 - int(y)) for v in scenarios[n]["paths"]
            )
            assert q["largest"]["n"] == 1024
            for ref, d in q["effects"].items():
                assert d == challenge.describe(
                    [a[0] - b[0] for a, b in zip(scenarios[n]["paths"], scenarios[ref]["paths"], strict=True)]
                )


@pytest.mark.parametrize("product", ["pool", *PRODUCTS])
def test_offline_reports_cover_both_starts_and_costs(product):
    root = HERE if product == "pool" else HERE / "products"
    html = root / ("report.html" if product == "pool" else product + "-report.html")
    raw = root / ("overview-result.json" if product == "pool" else product + "-result.json")
    assert raw.read_text().strip() in html.read_text()
    data = read(raw)
    assert data["mode"] == "pure_script" and not data["promotion"] and not data["schedule_change"]
    assert data["market"] == product
    assert set(data["accounts"]) == {n for n, z in ALL.items() if z[2] == product}
    for r in data["accounts"].values():
        assert len(r["periods"]) == 4
        for m in r["periods"].values():
            assert m["trades"] == len(m["fills"])
            assert m["trades"] + len(m["rejects"]) == m["signals"]
            assert sum(m["monthly"].values()) == m["net"]
            assert sum(s["n"] for s in m["products"].values()) == m["trades"]


def test_restart_gap_explains_one_cohort_overage():
    from itertools import islice

    scenario = next(islice(challenge.random_calendars(), 635, None))
    d = DAYS.index("2024-12-09")
    assert scenario[d] == 1
    for n, planned, loss, limit in (
        ("end.dynamic", 436200, 496118, 491930),
        ("end.three", 436200, 496118, 493978),
        ("end.two", 172660, 262660, 493750),
    ):
        b = operate(market(), n, "stress", 2023, mix=scenario, audit=False)
        rows = [t for t in b.orders if t.signal.i == d]
        assert sum(t.risk for t in rows) == planned <= limit
        assert sum(-t.priced.net for t in rows) == loss
        assert rows[0].before // 200 == limit
        assert rows[0].leg.gap and rows[0].key == "FL"
        assert all(-t.priced.net <= t.cap for t in rows)
        bad, over, _, _ = exposure.review(b.orders)
        assert not bad and over == ([d] if loss > limit else [])


def test_all_public_tables_have_consistent_rows():
    counts = Counter()
    for name in (
        "summary",
        "scenarios",
        "annual",
        "pairs",
        "screen",
        "stability",
        "funding",
        "without",
        "orders",
        "allocation",
        "exposure",
    ):
        with (HERE / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                assert None not in row
                counts[name] += 1
    assert counts == dict(
        summary=680,
        scenarios=6800,
        annual=3400,
        pairs=1348,
        screen=170,
        stability=56,
        funding=192,
        without=280,
        orders=13782,
        allocation=2120,
        exposure=20,
    )
