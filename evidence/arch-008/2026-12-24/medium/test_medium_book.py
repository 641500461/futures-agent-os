"""The portfolio cannot use which entries subsequently matched to choose its opportunity."""

from __future__ import annotations
from dataclasses import replace
from medium_source import DAYS, INDEX, month, WEEK, START
from medium_data import Entry, Universe
from medium_book import Policy, run, eligible_choice
from swing_paths import Result

PP = "DCE.pp"
CU = "SHFE.cu"
C = "DCE.c"
FIRST = INDEX["2021-08-02"]
assert WEEK[FIRST]


class NoOutcome(dict):
    def __getitem__(self, k):
        raise AssertionError("Looked at a blocked outcome")


def row(p, score, paths, risk=1000, i=FIRST):
    return Entry(
        month(p, i), [[risk, 1000000], [risk * 2, 2000000]], paths, {"trend": (1, False)}, "normal", {"z60": score}
    )


def feed(indexed):
    rows = [{} for _ in DAYS if _.startswith("2021")]
    for i, value in indexed.items():
        rows[i] = value
    return Universe((2021,), rows)


def leg(marks, gap=0):
    return Result("stop", 1, 2, 50, 50, 51, 50, 200, 200, 4000, -10, gap, 0, 0, 0, 1, marks)


def test_higher_priority_match_failure_uses_the_opportunity():
    rows = {PP: row(PP, 1, NoOutcome()), C: row(C, -2, {"h+main": "band"}), CU: row(CU, 3, NoOutcome(), 100001)}
    ledger = run(feed({FIRST: rows}), Policy("all", "trend", "hour"), "base")
    assert not ledger.account.orders
    assert ledger.flow["budget"] == ledger.flow["conflicts"] == ledger.flow["band"] == 1
    assert ledger.flow["signals"] == 3


def test_same_date_no_entry_on_close_and_stress_not_free():
    bars = {
        FIRST: {PP: row(PP, -1, {"h+main": leg([1000, 2100])})},
        FIRST + 1: {PP: row(PP, 1, NoOutcome(), i=FIRST + 1)},
    }
    rule = Policy(PP, "trend", "hour", daily=True)
    for case, net in (("base", 2600), ("stress", 3100 - 2 * (51 + 50) - 800)):
        ledger = run(feed(bars), rule, case)
        assert ledger.metric["net"] == net and ledger.flow["held"] == 1 and len(ledger.details) == 1
        assert ledger.account.cash == START + net
        assert ledger.metric["overnights"] == 1
    assert run(feed(bars), replace(rule, daily=False), "base").flow["held"] == 0


def test_stop_plan_and_short_variant_are_selected_before_marks():
    x = feed({FIRST: {PP: row(PP, 1, {"w+fast": leg([1300]), "w-fast": leg([-600])})}})
    assert run(x, Policy(PP, "trend", "wide", quick=True), "base").metric["net"] == 800
    assert run(x, Policy(PP, "trend", "wide", quick=True), "reverse").metric["net"] == -1100


def test_choices_cannot_rescue_concentrated_returns_or_earlier_losses():
    m = dict(
        trades=10,
        counts={"2021": 2, "2022": 8},
        annual={"2021": 400, "2022": 400},
        net=800,
        ex3=70,
        breach=0,
        margin_call=0,
        over_cap=0,
    )
    assert eligible_choice(m, m, m) == 70
    assert eligible_choice(dict(m, ex3=0), m, m) is None
    assert eligible_choice(m, dict(m, breach=1), m) is None
    assert eligible_choice(m, m, dict(m, net=-10)) is None
