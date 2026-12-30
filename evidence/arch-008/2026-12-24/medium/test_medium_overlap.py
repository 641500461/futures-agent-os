"""Post-study checks remain non-operational. No hindsight when incumbents fail to fill."""

from types import SimpleNamespace
from collections import Counter
from medium_overlap import classify_overlap, candidate, ordinal, admission, NEW, PP, FUEL
from medium_source import DAYS, INDEX, START
from test_medium_book import NoOutcome


def example(before, after, side=1, name=PP):
    return SimpleNamespace(
        begin=before,
        end=after,
        side=side,
        key=name,
        products=("DCE.pp",) if name == PP else ("SHFE.fu", "DCE.pp"),
        months=["DCE.pp2201"] if name == PP else ["SHFE.fu2201", "DCE.pp2201"],
    )


def test_overlap_uses_inclusive_trading_dates_and_pp_leg_of_fuel():
    p = example(3, 8)
    assert classify_overlap(p, [example(2, 3)]) == (True, False, True, False, 1)
    assert classify_overlap(p, [example(3, 5, 1, FUEL)]) == (True, True, False, True, 3)
    assert classify_overlap(p, [example(4, 5, -1), example(7, 8, 1)]) == (True, False, True, True, 4)
    assert classify_overlap(p, [example(9, 12)]) == (False, False, False, False, 0)


def test_overlap_reads_product_columns_for_single_account_keys():
    prior = example(3, 4)
    prior.key = "band"
    fuel = example(5, 6, 1, FUEL)
    fuel.key = "fu_pp"
    assert classify_overlap(example(3, 8), [prior, fuel]) == (True, True, True, True, 4)
    prior.products = ("DCE.c",)
    assert classify_overlap(example(3, 8), [prior]) == (True, True, False, False, 2)


def test_ordinal_uses_exchange_week_after_holiday():
    ords = ordinal(DAYS)
    assert ords[INDEX["2021-10-08"]] == 1
    assert ords[INDEX["2021-10-11"]] == 1
    assert ords[INDEX["2021-10-12"]] == 2
    assert max(ords) == 5


def test_no_fallback_when_primary_match_unknown():
    old = dict(risk=1000, reserve=2000, paths=NoOutcome())
    x = SimpleNamespace(votes={"fade": (1, True)}, checks=[(2300, 190000)], symbol="DCE.pp2109", paths=NoOutcome())
    new = candidate(x)
    assert new["risk"] == 2300 and new["side"] == 1
    assert admission([(PP, old), (NEW, new)], START, Counter())[0] == PP
    assert admission([(PP, {**old, "risk": 100001}), (NEW, new)], START, Counter())[0] == NEW
    x.votes["fade"] = (0, True)
    assert candidate(x) is None
