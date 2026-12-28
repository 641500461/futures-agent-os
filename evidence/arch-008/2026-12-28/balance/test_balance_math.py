"""Independent checks on cash, calendar exposure, paired comparisons and synchronized samples."""

from itertools import product
from functools import lru_cache
from math import ceil
import numpy as np
import pytest

from balance_rules import SPECS, PP, CU, HOG, CF, POINTS, STARTS, BOTH, read, build
from balance_diagnostics import complement, interval_stats, AUDIT
from balance_joint import compress, moments, estimate, SEED
from balance_windows import SIZE, COUNT, ACCOUNTS, slice_panel, marked, OUTPUT as WINDOWS
from balance_eval import CASH, RESULT, PAIR
from protect_book import operate, summary
from protect_eval import verdict


@lru_cache(maxsize=1)
def store():
    x, _ = build()
    return x, read(CASH), read(RESULT)["accounts"], read(AUDIT), read(WINDOWS)


def test_predeclared_primary_combinations():
    pair, four, five = POINTS
    assert (pair, four, five) == ("HS.FL.one", "AV.HS.FL.YC.one", "AV.CR.HS.FL.YC.one")
    assert [p for p, k, t in SPECS[pair].rules] == [HOG, CF]
    assert SPECS[five].without(CU).rules == SPECS[four].rules
    assert SPECS[four].rules[0] == (PP, "AV", 1500)


@pytest.mark.parametrize("year", STARTS)
@pytest.mark.parametrize("cost", BOTH)
def test_all_aggregate_ledgers_and_paired_differences(year, cost):
    _, accounts, scores, audit, _ = store()
    z = accounts[str(year)]
    stats = audit[str(year)][cost]
    assert len(z["scores"]) == len(scores) == 99 and len(z["paired"]) == 184
    assert len(z["controls"]) == 23
    for n, s in SPECS.items():
        v = z["scores"][n][cost]
        cash = z["daily"][n][cost]
        t = stats[n]
        assert len(cash["net"]) == v["n"] == (1446 if year == 2021 else 961)
        assert sum(cash["net"]) == sum(cash["journey"]["months"].values()) == sum(v["annual"].values()) == v["net"]
        assert v["gross"] - v["fee"] - v["slip"] == v["net"] == t["overall"]["net"]
        assert sum(w["net"] for w in t["components"].values()) == v["net"]
        assert v["trades"] == t["overall"]["trades"] and v["peak_slots"] <= s.slots
        assert verdict(scores[n]) == scores[n]["gate"]
        if len(s.rules) == 1:
            continue
        assert set(t["without"]) == {p for p, k, lim in s.rules}
        for p, a in t["without"].items():
            assert a["net"] + a["actual"] == v["net"]
            assert a["contribution"] - a["substitution"] == a["actual"]
            assert a["contribution"] == t["components"].get(p, {}).get("net", 0)
        assert sum(a["removed"] for a in t["omit"]["trials"]) == t["omit"]["signals"]
    for entry in read(PAIR)[str(year)].values():
        a, b = entry["from"], entry["to"]
        v = entry[cost]
        t = v["change"]
        assert t["extra"] - t["lost"] + t["repriced"] == v["delta"]
        assert v["delta"] == z["scores"][b][cost]["net"] - z["scores"][a][cost]["net"]
        assert sum(v["annual"].values()) == v["gross"] - v["costs"] == v["delta"]


def test_loss_months_are_not_correlations():
    a = interval_stats([-11, -9, -3, -6, 4, 2], [13, 4, 0, -8, -5, 8])
    assert (a["loss"], a["help"], a["worse"], a["fully"], a["neutral"]) == (4, 2, 1, 1, 1)
    assert a["covered"] == 15 and a["aggravated"] == -8 and a["change"] == 9
    assert interval_stats([0, 0], [1, -2])["corr"] is None
    v = complement(
        [50, -5, 5, -25, -5, 40],
        [0, 9, 4, 5, 7, 18],
        ["2024-01-02", "2024-01-03", "2024-02-01", "2024-02-02", "2024-03-01", "2024-03-04"],
    )
    assert v["months_list"] == [("2024-01", 45, 9), ("2024-02", -20, 9), ("2024-03", 35, 25)]
    assert (v["draw"], v["during"], v["peak_after"], v["low"]) == (30, 12, "2024-02-02", "2024-03-01")


@pytest.mark.parametrize("width", [2, 3])
def test_exact_conditional_variance_and_common_sampling(width):
    paths = [[5, -3, 4, 0, 12, -1], [-6, 0, 8, 2, -3, 1], [0, 0, 0, 0, 0, 0]]
    n = 6
    totals, sd, _, _ = moments(np.asarray(paths).T, width)
    length = n // width + 1

    def totals_for(index):
        idx = [(i + j) % n for i in index for j in range(width)][:n]
        return [sum(p[i] for i in idx) for p in paths]

    exhaustive = np.asarray([totals_for(q) for q in product(range(n), repeat=length)])
    np.testing.assert_allclose(exhaustive.mean(axis=0), totals)
    np.testing.assert_allclose(exhaustive.std(axis=0), sd)
    draws = 319
    random = np.random.default_rng([*SEED, width])
    sampled = np.asarray([totals_for(row) for row in random.integers(n, size=(draws, length))])
    z = (sampled - totals)[:, :2] / sd[:2]
    v = estimate(paths, width, draws, columns=1, orders=[16, 2, 0])
    assert v == estimate(paths, width, draws, columns=3, orders=[16, 2, 0])
    assert v["states"][2]["bounds"] == [None, None]
    k = ceil(draws * 0.95) - 1
    np.testing.assert_allclose(v["critical"], [sorted(z.max(axis=1))[k], sorted((-z).max(axis=1))[k]])
    for i, u in enumerate(v["states"]):
        assert u["ranks"] == [sorted(sampled[:, i])[t] for t in (16, 2, 0)]
    a, m = compress({"a": paths[0], "b": paths[0], "c": paths[1]})
    assert len(a) == 2 and m["a"] == m["b"] != m["c"]


def test_truncated_bootstrap_tail_has_an_independent_origin():
    x = np.asarray([[3, -1, 2, 0, 4]]).T
    sums, sd, b, t = moments(x, 3)
    assert list(b[:, 0]) == [4, 1, 6, 7, 6]
    assert list(t[:, 0]) == [2, 1, 2, 4, 7]
    sums2 = [p + q for p in b[:, 0] for q in t[:, 0]]
    assert np.mean(sums2) == sums[0]
    np.testing.assert_allclose(np.std(sums2), sd[0])


@pytest.mark.parametrize("i", [0, 253, 485, 607, 704, 932, COUNT - 1])
def test_independent_one_year_restarts_do_not_book_future_exits(i):
    x, _, _, _, w = store()
    part = slice_panel(x, i)
    assert all(not any(seq[SIZE:]) for seq in part.signals.values())
    for n in ACCOUNTS:
        old = w[n]["stress"]["observations"][i]
        assert marked(part, SPECS[n], "stress", old[0]) == old
        b = operate(part, SPECS[n], "stress")
        assert all(t.begin < SIZE for t in b.orders)
        assert sum(b.net[:SIZE]) == old[1] and old[1] >= old[2]
        assert sum(t.end >= SIZE for t in b.orders) == old[3]
        if i == 485:
            original = operate(x, SPECS[n], "stress", first=2023)
            assert original.net[:SIZE] == b.net[:SIZE]


def test_dated_fee_repricing_is_rebooked_without_forging_a_signal():
    x, _, _, v, _ = store()
    from protect_diagnostics import revised_panel

    r = revised_panel(x)
    for n in POINTS:
        b = operate(r, SPECS[n], "stress", first=2023)
        assert summary(b, True)["net"] == v["2023"]["stress"][n]["tariff"]["net"]
