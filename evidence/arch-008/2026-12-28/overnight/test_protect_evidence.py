"""Verify frozen rules, old controls, risk and presentation against the delivered evidence."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import pytest

from protect_rules import (
    PLAN,
    PRODUCTS,
    PP,
    CU,
    HOG,
    CF,
    Y,
    IDEAS,
    base,
    HERE,
    DAYS,
    read,
    market,
    prior,
    decide,
    old,
)
from protect_source import INDEX, history, ref
from protect_paths import RATIOS, FIXED, GAP, DAY
from protect_book import SPECS, FIVE, CHALLENGES, panel, operate, summary, featured
from protect_eval import FAMILIES, RESULT, BOTH, STARTS, verdict
from protect_diagnostics import OUTPUT
from protect_labels import describe, table


@lru_cache(maxsize=1)
def data():
    return panel(history()), read(RESULT), read(OUTPUT)


def test_sources_local_bounds_and_full_coverage():
    assert PLAN["inputs"] == base.PLAN["inputs"] and PLAN["inputs"]["seconds"] == [300, 86400]
    assert PLAN["mode"] == "pure_script" and PLAN["inputs"]["local_only"] and not PLAN["inputs"]["order_authority"]
    assert (DAYS[0], DAYS[-1], len(DAYS)) == ("2021-01-04", "2026-12-21", 1446)
    assert PRODUCTS == (PP, CU, HOG, CF, Y)
    assert all(describe(p, n) for p, n in SPECS)
    doc = read(INDEX)
    previous = read(ref.INDEX)
    assert len(doc["parts"]) == 24 and set(doc["coverage"]) == set(PRODUCTS)
    for p in PRODUCTS:
        a, b = doc["coverage"][p], previous["coverage"][p]
        assert a["main_days"] == b["main_days"] and a["main_5m"] == 3 * a["main_bars"] == b["main_5m"]
        assert a["ready"] == b["ready"]
        assert a["main_days"] == (1441 if p == HOG else 1446)
        assert a.get("main_empty", 0) == 0 and doc["controls"][p] > 0
    assert doc["coverage"][PP]["later_empty_5m"] == 408 and doc["coverage"][HOG]["main_empty_5m"] == 1


def test_account_free_predicates_and_exact_directions():
    x = data()[0]
    observed = Counter()
    for i, row in enumerate(ref.history()):
        for p, u in row["markets"].items():
            menu = x.signals[p][i]
            if isinstance(u, str):
                assert menu is None
                continue
            expected = decide(p, u["facts"], u["extra"])
            parent = base.decide(p, u["facts"], u["extra"])
            assert expected.keys() == menu.keys()
            for k, item in expected.items():
                origin = parent[IDEAS[p][k][1]]
                assert (origin.side, origin.cut, origin.age) == (item.side, item.cut, item.age)
                assert menu[k]["risk"] > 0 and menu[k]["side"] == origin.side
                observed[p, k] += 1
            if p == PP and "B2" in menu:
                assert menu["B2"]["cut"] > 600 and "PT" in menu
                assert ("S2" in menu) != ("L2" in menu)
                assert menu["PT"] == menu["S2" if "S2" in menu else "L2"]
            if p == CU and "B0" in menu:
                assert menu["GN"]["risk"] == menu["CFX"]["risk"] == menu["CFD"]["risk"]
                assert menu["CA"]["risk"] == menu["CGP"]["risk"] == menu["CN"]["risk"]
    assert observed[PP, "S2"] == 61 and observed[PP, "L2"] == 47 and observed[CU, "GN"] == 90
    assert all(observed[p, k] > 0 for p in PRODUCTS for k in IDEAS[p])


@pytest.mark.parametrize("p", PRODUCTS)
def test_protection_uses_actual_fill_distance_and_whole_ticks(p):
    x = data()[0]
    total = 0
    for day, menu in zip(DAYS, x.signals[p], strict=True):
        for e in (menu or {}).values():
            k = e["exit"]
            raw = e["paths"]["base"]
            assert e["risk"] == e["distance"] + e["entry_band"] + e["friction"]
            assert (k in FIXED) == bool(e["entry_band"])
            assert e["months"] == [prior.lots(p, day)[0]]
            if isinstance(raw, str):
                assert raw in ("empty", "band")
                continue
            assert raw["start"] == market.minute(day, old.entry(e["cut"]))
            assert raw["start"] >= market.minute(day, e["cut"] + 15)
            assert raw["r"] + e["friction"] <= e["risk"]
            if k in RATIOS:
                tick = raw["costs"][0][4]
                assert raw["reward"] % tick == 0
                assert 0 <= 2 * raw["reward"] - RATIOS[k] * raw["r"] < 2 * tick
                assert "through" in e["paths"]
                if raw["reason"] == "target":
                    assert sum(sum(v) for v in raw["marks"]) == raw["reward"]
            if k in DAY:
                assert not raw["carry"] and raw["through"] == day
            if k in GAP:
                for t, v, decision, room in raw.get("checks", []):
                    assert t % 1440 == 870 and t <= raw["end"]
                    if decision != "friday":
                        assert bool(decision) == (v is None or v < e["friction"] or room < e["gap95"])
                    if decision and raw["reason"] in ("guard", "friday"):
                        assert raw["end"] >= t + 15
            total += 1
    assert total > 0


@pytest.mark.parametrize("p", (*PRODUCTS, "first2", FIVE))
def test_fresh_starts_and_components(p):
    x, results, audit = data()
    n = featured(p)
    spec = SPECS[p, n]
    r = results["accounts"][p][n]
    for year in STARTS:
        for c in BOTH:
            b = operate(x, spec, c, first=year)
            m = r["metrics" if year == 2021 else "recent"][c]
            assert summary(b, True) == m
            assert b.days == tuple(day for day in DAYS if int(day[:4]) >= year)
            assert b.orders[0].before == 100000000
            parts = audit[str(year)][p][n][c]
            z = parts["overall"]
            assert z["jump"] + z["other"] - z["fees"] - z["slip"] == m["net"]
            assert z["gap_stops"] + z["intraday_stops"] == m["gaps"]
            if p == FIVE:
                assert m["peak_slots"] == 2 and m["concurrent_dates"] > 0
                assert sum(v["net"] for v in parts["components"].values()) == m["net"]
                for q, w in parts["without"].items():
                    assert w["net"] == m["net"] - w["contribution"] + w["substitution"]
                    assert not any(s[0] == q for s in spec.without(q).rules)


def test_correction_and_concentration_vetoes_are_retained():
    _, record, _ = data()
    assert record["families"] == FAMILIES
    assert record["totals"]["2021"]["prior"] == 187 and record["totals"]["2023"]["prior"] == 34
    assert len(table(HERE / "screen.csv")) == len(SPECS)
    assert len(table(HERE / "scenarios.csv")) == len(SPECS) * 17 * 2
    assert len(table(HERE / "rolls.csv")) == 152
    for p, n in SPECS:
        row = record["accounts"][p][n]
        assert row["gate"] == verdict(row)
        for c in BOTH:
            for a, bs in (("metrics", "bounds"), ("recent", "recent_bounds")):
                v = row[a][c]
                bounds = row[bs][c]
                assert len(bounds) == (3 if v["net"] > 0 else 0)
                for b in bounds:
                    assert b["draws"] == 200000 and b["joint"] <= b["corrected"] <= b["low"]
                if row["gate"]["full"]:
                    assert v["after_both"] > 0 and all(b["joint"] > 0 for b in bounds)
        if row["gate"]["full"]:
            assert all(row["metrics"][k]["net"] > 0 for k in CHALLENGES)
