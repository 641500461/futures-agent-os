"""Prove causality and discrete sizing, including rejected and partially executed attempts."""

from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from itertools import product
import pytest

from size_rules import (
    PP,
    CU,
    HOG,
    Y,
    CF,
    DAYS,
    CORE,
    PRODUCTS,
    PLAN,
    TIERS,
    START,
    STARTS,
    FEATURES,
    TRAILING,
    FIRST,
    Signal,
    Panel,
    build,
    triggers,
    old,
    ss,
    ALL,
    SPECS,
    CASES,
)
from size_book import schedule, costs, operate, measure, settle, desired, validate
from size_reference import choose_quantity


@pytest.fixture(scope="module")
def pool():
    return build(verify=True)


def make(p=PP, risk=20000, reserve=800000, role="core", i=0):
    return Signal(
        i,
        p,
        CORE[p] if role == "core" else "A",
        role,
        p + "2105",
        600,
        1,
        risk,
        reserve,
        ss.grid(p, DAYS[i]) * ss.costs(p)[0].mult,
    )


def test_current_scope_is_a_script_only():
    assert PLAN["mode"] == "pure_script" and PLAN["task"] == "ARCH-008"
    assert tuple(CORE) == PRODUCTS == (PP, CU, HOG, CF, Y)
    assert len(SPECS) == 154 and len(ALL) == 170 and len(CASES) == 20
    assert (DAYS[0], DAYS[FIRST[2023]], DAYS[-1]) == ("2021-01-04", "2023-01-03", "2026-12-21")
    assert len(DAYS) == len(set(DAYS)) == 1446
    assert TIERS == {PP: 1500, CU: 5000, HOG: 5000, CF: 5000, Y: 5000}


@pytest.mark.parametrize("p", PRODUCTS)
def test_signal_clocks_and_delivery(pool, p):
    found = Counter()
    for s in pool.quotes.values():
        if s.p != p:
            continue
        found[s.k] += 1
        assert s.key == pool.reverse[s.key].key and pool.reverse[s.key].side == -s.side
        assert p != HOG or DAYS[s.i] >= "2021-01-11"
        for key, path in pool.paths[s.key].items():
            if isinstance(path, str):
                assert path in ("band", "empty")
                continue
            assert path["through"] == DAYS[s.i + len(path["marks"]) - 1] and path["through"][:4] == DAYS[s.i][:4]
            if s.role == "core":
                assert path["start"] >= ss.minute(DAYS[s.i], s.cut)
            else:
                assert path["start"] == ss.minute(DAYS[s.i], s.cut + (20 if key == "delay" else 5))
            if s.role == "day":
                assert path["through"] == DAYS[s.i]
            assert path["costs"][0][4] == s.tick
    assert found[CORE[p]] and all(v == pool.coverage[p][k] for k, v in found.items())


def test_intraday_and_swing_use_same_completed_features():
    def available(**change):
        row = dict(short=1, trend=1, d5=1, flow=0.1, eff=0.30, hot=1)
        row.update(change)
        return {k: r for k, s, r in triggers(PP, 0, [[0, 1], [row.get(k, 0) for k in FEATURES + TRAILING]])}

    assert available() == {"A": "day", "H": "day", "MA": "day", "SA": "swing", "RA": "swing"}
    assert available(eff=0.299)["RA"] == "day"
    assert "H" not in available(eff=0.299)
    assert "H" not in available(flow=0)
    for k in ("short", "trend", "d5", "hot"):
        assert not available(**{k: 0})


def test_no_paths_visible_to_allocator():
    s = make()
    assert not hasattr(s, "paths") and not hasattr(s, "end")
    assert schedule(START, "one", 5, [s], []) == [(s, "attempt", 150000, 1, 1, s.risk, s.reserve)]
    c = make(CU, 180000, 7_500_000)
    oil = make(Y, 80000, 1_600_000)
    assert desired("reserve", True, START, 500000, 0, c) == 1
    assert desired("reserve", True, START, 500000, 0, oil) == 5
    assert costs(c, 2) == (370000, 15010000)
    assert costs(oil, 3) == (248000, 4808000)


@pytest.mark.parametrize("mode", ["one", "reserve", "risk", "dynamic", "two", "three"])
def test_enumerate_sizing_near_each_boundary(mode):
    for cash, p, r, hold, role in product(
        (START, START - 1, START // 2, 2 * START, 0),
        PRODUCTS,
        (10000, 44999, 90000, 150000, 150001, 250000, 500000, 500001),
        (0, 135000, 299999),
        ("day", "core"),
    ):
        s = make(p, r, 2_000_000, role)
        active = []
        prior = []
        if hold:
            peer = CU if p != CU else Y
            active = [SimpleNamespace(products=(peer,), role="core", risk=hold, reserve=8000000)]
            prior = [(peer, hold, 8000000, False)]
        _, code, cap, n, q, risk, amt = schedule(cash, mode, 5, [s], active)[0]
        assert n <= q <= 5 and cap == min(cash, START) * TIERS[p] // 1_000_000
        if mode not in ("two", "three"):
            assert choose_quantity(s, prior, mode, cash, 2) == ((n, risk, amt) if n else None)
        assert (code == "attempt") == bool(n)
        if n:
            assert risk + hold <= min(cash, START) // 200 and risk <= cap and amt <= cash
            assert costs(s, n) == (risk, amt)
            if n > 1 and mode in ("two", "three"):
                assert role == "core" and amt <= min(START, cash) // 10
                assert risk + 2 * (n - 1) * s.tick <= min(START, cash) // (400 if mode == "two" else 600)


def test_risk_budget_not_recycled_on_failed_fill():
    panel = Panel()
    a = make(CU, 300000)
    b = replace(make(Y, 230000), cut=645)
    c = replace(a, cut=650, k="E", role="swing")
    for s in (b, c, a):
        panel.register(s, {"base": "band"}, replace(s, side=-1))
    log = []
    result = operate(panel, "end.one", "base", journal=log)
    assert [s[0] for s in log] == [a, b, c]
    assert [s[-1] for s in log] == ["band", "joint", "held"]
    assert result.cash == START and not result.orders
    rejected = replace(a, risk=500001)
    assert [z[1] for z in schedule(START, "one", 5, [rejected, b], [])] == ["budget", "attempt"]


def test_supplement_reserve_and_target_rounding():
    a, b = make(PP, 95000, role="day"), make(CF, 60000, role="swing")
    assert [s[1] for s in schedule(START, "dynamic", 5, [a, b], [])] == ["attempt", "sleeve"]
    assert [s[1] for s in schedule(START, "one", 5, [a, b], [])] == ["attempt", "attempt"]
    assert schedule(START, "one", 5, [make(PP, reserve=START + 1)], [])[0][1] == "capital"
    assert schedule(START, "dynamic", 5, [make(HOG, risk=499999)], [])[0][3] == 1


@pytest.mark.parametrize("year,tag", product(STARTS, ("old4.one", "old5.one")))
def test_reproduce_old_single_slot(pool, year, tag):
    k = old.WITH_CU if tag == "old5.one" else old.TARGET
    for case in ("base", "stress", "combined", "through_stress", "reverse"):
        before = old.operate(pool.archive, old.SPECS[k], case, first=year)
        b = operate(pool, tag, case, year)
        assert before.net == b.net and before.cash == b.cash and before.orders == b.orders
        assert all(t.quantity == 1 for t in b.orders)


def test_contracts_do_not_inflate_trade_count(pool):
    m = measure(operate(pool, "end.dynamic", "stress"))
    assert m["lots"] == 444 and m["multi"] == 70 and m["trades"] == 290
    assert m["counts"] == dict(zip(map(str, range(2021, 2027)), [30, 56, 56, 50, 54, 44], strict=True))
    assert m["peak_risk"] == 499768 and m["peak_margin_bound"] == 14326800
    assert m["exceeded_plan"] == 10 and not (m["breach"] or m["cohort_over"] or m["over_cap"])
    assert m["net"] == 19842804 and m["dd"] == 2371840 and m["extra_slip"] == 286000
    assert m["net"] == m["gross"] - m["fee"] - m["slip"]


def test_integer_price_for_extra_contracts(pool):
    b = operate(pool, "end.dynamic", "stress")
    t = next(t for t in b.orders if t.quantity == 5)
    one = settle(pool, t.signal, "stress", 1)[1]
    bigger = settle(pool, t.signal, "impact", 5)[1]
    assert t.priced.net == 5 * one.net - 8 * t.signal.tick == bigger.net + 8 * t.signal.tick
    assert t.priced.fee_in == 5 * one.fee_in
    partial = operate(pool, "end.dynamic", "partial")
    assert all(t.quantity == 1 for t in partial.orders)
    assert sum(t.request for t in partial.orders) > len(partial.orders)
    assert all(t.risk == t.signal.risk for t in partial.orders)
    assert measure(partial)["extra_slip"] == 0


def test_validation_rejects_changing_quantity_without_rebooking(pool):
    b = operate(pool, "base.dynamic", "stress")
    t = next(t for t in b.orders if t.quantity > 1)
    t.quantity -= 1
    with pytest.raises(ValueError, match="MULTIPLIER"):
        validate(b, 5, "dynamic", "stress")
