"""Audit boundaries on dates, directions, budgets, decisions and cash allocation."""

from collections import Counter
from itertools import product
from functools import lru_cache
import pytest
from transfer_rules import (
    HERE,
    CU,
    PP,
    HOG,
    CF,
    Y,
    PRODUCTS,
    LABELS,
    COPPER,
    TRIPLE,
    TARGET,
    WITH_CU,
    WINDOWS,
    PARENTS,
    SPECS,
    PAIRS,
    TESTS,
    DAYS,
    FAMILY,
    CONTRASTS,
    TIERS,
    STARTS,
    BOTH,
    history,
    build,
    labels,
    read,
    with_copper,
)
from transfer_eval import CASH, DECISIONS, references
from protect_book import operate, summary
from five_book import operate as independently


@lru_cache(maxsize=1)
def inputs():
    x, records = build()
    return x, records, read(CASH)


def test_frozen_context():
    plan = read(HERE / "strategy.json")
    assert plan["mode"] == "pure_script" and plan["task"] == "ARCH-008"
    assert plan["dates"] == [DAYS[0], DAYS[-1]] == ["2021-01-04", "2026-12-21"]
    assert len(DAYS) == len(set(DAYS)) == 1446
    assert sorted(DAYS) == list(DAYS)
    assert len([d for d in DAYS if d >= "2023"]) == 961
    assert len(plan["accounts"]) == len(SPECS) == 143
    assert [
        len([n for n, v in SPECS.items() if v.group == g]) for g in ("three", "four", "hog", "five", "metal", *PRODUCTS)
    ] == [24, 24, 6, 30, 30, 3, 15, 4, 4, 3]
    assert FAMILY == 800 and CONTRASTS == 1030 and len(PAIRS) == 331
    assert TESTS["widths"] == [10, 20, 40] and TESTS["draws"] == 200000 and TESTS["wider"] == 5000
    assert len(references()) == 23


@pytest.mark.parametrize("side,week,move,strong", product((-1, 1), (-1, 0, 1), (-1, 0, 1), (True, False)))
def test_exhaustive_predicates(side, week, move, strong):
    d = labels(side, week, move, strong, 525, [510] * 30 + [540] * 30)
    assert d["median_twice"] == 1050
    agree = int(side == week) + int(side == move)
    assert set(d["labels"]) == {
        "CGL",
        "CWY" if side == week else "CWN",
        "CDY" if side == move else "CDN",
        "CEY" if strong else "CEN",
        "C" + str(agree),
        "CUp" if side == 1 else "CDn",
    }
    assert "CGH" in labels(side, week, move, strong, 526, [510] * 30 + [540] * 30)["labels"]
    assert not {"CGL", "CGH"}.intersection(labels(side, week, move, strong, 0, [0] * 59)["labels"])


def test_past_only_gap_reference_and_opposite_definition():
    x, records, _ = inputs()
    assert len(records) == 90 and records == read(DECISIONS)
    previous = []
    for i, f in enumerate(history()):
        r = f["markets"][CU]
        if isinstance(r, str):
            assert f["day"] not in records
            continue
        q = x.signals[CU][i]
        if "CA" in q:
            d = records[f["day"]]
            assert d["gap"] == r["extra"]["buffer"]
            assert d["history"] == min(len(previous), 60)
            ref = sorted(previous[-60:])
            assert d["median_twice"] == (sum(ref[29:31]) if len(ref) == 60 else None)
            assert all(q[k] is q["CA"] for k in d["labels"])
            assert q["CA"]["cut"] == 600 and set(d["labels"]) == set(LABELS) & q.keys()
        else:
            assert not set(q) & set(LABELS)
        previous.append(r["extra"]["buffer"])
    assert Counter(k for d in records.values() for k in d["labels"]) == dict(
        CGL=54, CGH=30, CWN=42, CWY=48, CDY=48, CDN=42, CEN=81, CEY=9, C2=36, C1=24, C0=30, CDn=49, CUp=41
    )


def test_risk_and_single_seat_design():
    assert all(t.slots == 1 and not t.opposite for t in SPECS.values())
    assert TIERS[PP] == 1500 and all(TIERS[p] == 5000 for p in (CU, HOG, CF, Y))
    assert SPECS[WINDOWS[8]].rules == ((PP, "AV", 1500), (HOG, "HL", 3000), (CF, "FL", 5000), (Y, "YT", 5000))
    assert all(b.tier == 5000 for b in SPECS.values() if len(b.rules) > 1)
    for p, k in product(PARENTS, COPPER):
        assert SPECS[with_copper(p, k)].without(CU).rules == SPECS[p].rules


def test_hog_budget_only_oil_exit_only():
    x, _, _ = inputs()
    for e in x.signals[HOG]:
        if e:
            assert ("HL" in e) == ("HS" in e)
            if "HL" in e:
                assert e["HL"] is e["HS"]
    for e in x.signals[Y]:
        if e:
            assert e["YC"].keys() == e["YT"].keys()
            assert {k for k in e["YT"] if e["YT"][k] != e["YC"][k]} <= {"exit", "paths"}


@pytest.mark.parametrize("year,cost", product(STARTS, BOTH))
def test_funded_cash_independent_engine(year, cost):
    x, _, cash = inputs()
    base = cash[str(year)]
    assert base["totals"]["previous"] == 391 and base["totals"]["parallel_ledger"] == 1573
    for name in [TARGET, TRIPLE, WITH_CU, WINDOWS[8], with_copper(TARGET, "CDn"), with_copper(TRIPLE, "CGH")]:
        spec = SPECS[name]
        a = operate(x, spec, cost, first=year)
        b = independently(x, {p: (k, t) for p, k, t in spec.rules}, cost, first=year)
        assert a.net == b.net == base["daily"][name][cost]["net"]
        assert a.orders == b.orders and a.cash == b.cash == 100000000 + sum(a.net)
        assert all(t.end < u.begin for t, u in zip(a.orders, a.orders[1:], strict=False))
        assert summary(a, True) == base["scores"][name][cost]


def test_march_copper_cannot_share_the_hog_seat():
    x, _, _ = inputs()
    journal = []
    b = operate(x, SPECS[WITH_CU], "stress", journal=journal)
    assert [(t[1], t[3]) for t in journal if t[0] in ("2026-03-16", "2026-03-18")] == [(HOG, "trades"), (CU, "held")]
    assert [(b.days[t.end], t.priced.net) for t in b.orders if b.days[t.begin] == "2026-03-16"] == [
        ("2026-04-14", 2955214)
    ]
    z = operate(x, SPECS[with_copper(TRIPLE, "CA")], "stress")
    assert [t.priced.net for t in z.orders if z.days[t.begin] == "2026-03-18"] == [3305416]
