"""Audit the chronology, independent cash restarts and empirical stress quantiles."""

from __future__ import annotations
from functools import lru_cache
from statistics import median
import pytest
from balance_rules import STARTS, SPECS, DAYS, POINTS, build, read
from balance_calendar import OUTPUT as YEARS, TESTS, SCOPE, rank, train, bounded, TIMES as COSTS
from balance_mixed import OUTPUT, N, BOOKS, MODES, schedules, schedule_panel, menu, observe
from protect_book import operate


@lru_cache(maxsize=1)
def inputs():
    x, _ = build()
    return x, menu(x), read(YEARS), read(OUTPUT)


def test_selection_checks_no_other_fields_or_outcomes():
    a = dict(net=5000, dd=4, clean=True, trades=1)
    trials = {
        "z": a,
        "q": a,
        "a": {**a, "net": 2000, "dd": 1},
        "zero": {**a, "dd": 0},
        "empty": {**a, "trades": 0},
        "breach": {**a, "clean": False},
        "c": {**a, "net": 10000, "dd": 8},
    }
    assert rank(trials) == ["zero", "a", "c", "q", "z"]
    assert rank({"lower": {**a, "net": -29}, "higher": {**a, "net": -1}})[0] == "higher"


@pytest.mark.parametrize("year", TESTS)
def test_ranking_locked_on_truncated_bars_and_held_year_starts_flat(year):
    x, _, cal, _ = inputs()
    rec = cal[str(year)]
    i = rec["stop"]
    assert x.days[i - 1] == rec["through"] < rec["start"] == x.days[i]
    prior = bounded(x, 0, i)
    assert len(prior.days) == i
    history, ranks = train(prior, year)
    assert history == rec["history"] and ranks == rec["ranks"]
    j = DAYS.index(rec["end"]) + 1
    held = bounded(x, i, j)
    for g, keys in SCOPE.items():
        a = rec["groups"][g]
        selected = a["leader"]
        assert selected == ranks[g][0] and selected in keys
        assert all(d.startswith(str(year)) for d in held.days)
        for c in COSTS:
            b = operate(held, SPECS[selected], c)
            assert a["test"][selected][c]["net"] == sum(b.net)
            if b.orders:
                assert b.orders[0].before == 100000000
        assert median(a["test"][n]["stress"]["net"] for n in keys) == a["median"]
        assert 1 <= a["paths"] <= a["n"]
    if year < 2025:
        assert rec["groups"]["four"]["paths"] == 1
    assert rec["groups"]["four"]["leader"] == "SA.HS.FL.YC.one"


@pytest.mark.parametrize("year", STARTS)
@pytest.mark.parametrize("mode", MODES)
def test_all_scheduled_cash_and_differences_have_identical_indices(year, mode):
    x, options, _, mix = inputs()
    t = mix[str(year)][mode]

    def q(v):
        s = sorted(v)
        assert len(s) == N == 1024
        return [s[i - 1] for i in (52, 512, 973)]

    for n in BOOKS:
        raw = t["paths"][n]
        assert t["summary"][n]["net"] == q(r["net"] for r in raw)
        assert t["summary"][n]["dd"] == q(r["dd"] for r in raw)
        assert t["summary"][n]["tail"] == q(r["tail"] for r in raw)
        assert all(sum(r["year"].values()) == r["net"] and r["tail"] <= r["net"] for r in raw)
    for k, v in t["changes"].items():
        a, b = k.split(">")
        for field in ("net", "dd", "tail"):
            u = [z[field] - r[field] for r, z in zip(t["paths"][a], t["paths"][b], strict=True)]
            assert v[field]["margins"] == q(u)
            assert v[field]["up"] == sum(k > 0 for k in u) and v[field]["same"] == u.count(0)
    for i, (times, gone) in enumerate(schedules()):
        if i not in (0, 63, 522, 1023):
            continue
        replay = schedule_panel(options, times, gone if mode == "one_in_ten" else None)
        for n in BOOKS:
            b = operate(replay, SPECS[n], "stress", first=year)
            assert observe(b) == t["paths"][n][i]


def test_joint_omissions_do_not_create_a_new_performance_gate():
    _, _, _, mix = inputs()
    four = POINTS[1]
    alt = "AV.HS.FL.YT.one"
    t = mix["2023"]["one_in_ten"]
    assert t["summary"][four]["positive"] == t["summary"][alt]["positive"] == 1024
    assert t["summary"][four]["positive_tail"] == 360 and t["summary"][alt]["positive_tail"] == 730
    assert t["changes"][four + ">" + alt]["net"]["up"] == 1019
    assert mix["2021"]["one_in_ten"]["changes"][four + ">" + alt]["net"]["up"] == 687
