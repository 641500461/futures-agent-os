"""Checks on the post-hoc exposure attribution, separated from the fixed investment screen."""

from __future__ import annotations
from dataclasses import replace
from types import SimpleNamespace
from collections import Counter
import pytest
import slow_rules as s
import slow_book as books
import slow_overlap as diagnostic
from slow_output import read_rows


@pytest.fixture(scope="module")
def data():
    return s.read(diagnostic.OUT)


def test_transitive_intersections_respect_delivery_and_direction():
    rows = [
        ("X", 1, 5, 9, "b"),
        ("X", 1, 1, 5, "a"),
        ("X", 1, 8, 15, "c"),
        ("X", 1, 16, 20, "d"),
        ("X", -1, 1, 20, "e"),
        ("Y", 1, 1, 20, "f"),
    ]
    got = {tuple(v[-1] for v in q) for q in diagnostic.components(rows)}
    assert got == {("a", "b", "c"), ("d",), ("e",), ("f",)}
    with pytest.raises(ValueError):
        list(diagnostic.components([("X", 1, 2, 1, "bad")]))


def test_opposite_or_nonmatching_proposals():
    first = s.Signal(81, s.CF, "S1", "core", "A", 600, 1, 100, 200, 25)
    second = replace(first, k="S4")
    opposite = replace(first, k="S6", side=-1)
    stock = SimpleNamespace(paths={first.key: 1, second.key: 1}, terms={first.key: 5, second.key: 5})
    assert diagnostic.reduce_day(stock, [second, first]) == first
    assert diagnostic.reduce_day(stock, [opposite, first]) is None
    with pytest.raises(ValueError):
        diagnostic.reduce_day(stock, [first, replace(second, risk=99)])
    with pytest.raises(ValueError):
        diagnostic.reduce_day(stock, [first, replace(second, cut=615)])
    stock.paths[second.key] = 2
    with pytest.raises(ValueError):
        diagnostic.reduce_day(stock, [first, second])


def test_same_polypropylene_event(data):
    d = data[s.PP]["exposure"]["stress"]
    a = d["summary"]
    assert (a["trades"], a["dates"], a["groups"], a["shared_trades"]) == (72, 55, 28, 63)
    i = a["dominant"]["L7"]["episode"]
    assert a["dominant"]["L2"]["episode"] == i
    g = d["groups"][i]
    assert (g["start"], g["end"], g["contract"], g["rules"]) == (
        "2021-09-13",
        "2021-10-13",
        "DCE.pp2201",
        "L2|L4|L7|L8",
    )
    assert {k: g["removal"][k]["rebook"] for k in ("L2", "L7")} == {"L2": -209500, "L7": -300900}


@pytest.mark.parametrize("product", s.GROUP)
@pytest.mark.parametrize("cost", s.BOTH)
def test_overlap_removal_reconciles(data, product, cost):
    info = data[product]["exposure"][cost]
    rows = info["groups"]
    entries = [
        r
        for r in read_rows(s.HERE / "orders.csv")
        if r["restart"] == 2021 and r["cost"] == cost and r["account"] in s.NAMES_BY[product]
    ]
    assert len(entries) == info["summary"]["trades"]
    assert Counter((r["account"], r["date"], r["net"]) for r in entries) == Counter(
        (v["rule"], v["entry"], v["net"]) for g in rows for v in g["trades"]
    )
    for g in rows:
        for k, z in g["removal"].items():
            active = [r for r in entries if r["account"] == k and g["start"] <= r["date"] <= g["end"]]
            assert len(active) == z["exposed"] <= z["suppressed"]
            assert z["fixed"] == z["original"] - sum(r["net"] for r in active)
            assert z["fixed"] + z["reassigned"] == z["rebook"] == z["original"] + z["delta"]


def test_shared_clock_counts_and_reservations(data):
    t = books.build()
    expected = {s.CF: (356, 309, 102, 78, 2688340, -772380), s.PP: (170, 117, 79, 28, 62800, -40300)}
    for p in s.GROUP:
        proposals, aliases, counts = diagnostic.common(t, p)
        assert counts == data[p]["shared"]["facts"] and counts["conflicts"] == 0
        assert set(aliases) == {v.i for v in proposals}
        assert all(s.throttle(p, b.i, a.i) for a, b in zip(proposals, proposals[1:]))
        m = data[p]["shared"]["books"]
        all_stress = m["2021"]["stress"]
        assert all_stress["safe"] and not all_stress["breach"]
        assert (
            counts["votes"],
            counts["days"],
            len(proposals),
            all_stress["trades"],
            all_stress["net"],
            m["2025"]["stress"]["net"],
        ) == expected[p]
        assert all_stress["ex3"] < 0
        assert all_stress["net"] - max(all_stress["annual"].values()) < 0
        assert len(aliases) == len(proposals)
        assert all(aliases[q.i][0] == q.k for q in proposals)


def test_supplementary_costs_never_alter_nomination():
    rows = read_rows(diagnostic.BOOKS)
    trades = read_rows(diagnostic.ORDERS)
    assert len(rows) == 120 and len(trades) == 436
    for row in rows:
        assert row["gross"] - row["fee"] - row["slip"] - row["penalty"] == row["net"]
        if row["cost"] in s.BOTH:
            filled = [v for v in trades if all(v[f] == row[f] for f in ("product", "restart", "cost"))]
            assert len(filled) == row["trades"]
            assert sum(v["net"] for v in filled) == row["net"]
            assert all(v["risk"] <= v["cap"] for v in filled)
            assert all(v["end"] < w["start"] for v, w in zip(filled, filled[1:]))
    assert all(v["direction"] == 1 for v in trades if v["product"] == s.PP)
    assert s.read(s.HERE / "nominations.json")["names"] == []
    assert not s.read(s.HERE / "overview-result.json")["promotion_eligible"]
