"""Falsification of cross-member attribution and common shock accounting."""

from functools import lru_cache
from itertools import permutations
from collections import Counter
import pytest
from balance_rules import build, read, SPECS, BOTH, STARTS, POINTS, PP, HOG, CU, CF
from balance_eval import CASH
from balance_members import OUTPUT as MEMBERS, enabled, attribute, BOOKS, CASES_USED
from balance_diagnostics import AUDIT
from balance_bridge import OUTPUT as BRIDGES, trace, rebook
from balance_misses import OUTPUT as MISSES, members
from balance_mixed import menu, schedules, schedule_panel, quantiles, TIMES
from protect_book import operate, summary
from protect_dependence import miss
from protect_diagnostics import fill_change


@lru_cache(maxsize=1)
def inputs():
    x, _ = build()
    return x, read(CASH), read(AUDIT), read(MEMBERS), read(BRIDGES), read(MISSES), menu(x)


@pytest.mark.parametrize("year", STARTS)
@pytest.mark.parametrize("c", BOTH)
def test_accounting_for_every_removed_member_and_execution(year, c):
    x, ledger, audit, _, records, _, _ = inputs()
    y = str(year)
    for key, v in records[y][c].items():
        n, k = key.split(">")
        old = ledger[y]["scores"][n][c]
        if k.startswith("without "):
            p = k.split()[1]
            new = audit[y][c][n]["without"][p]
            assert old["net"] - new["net"] == new["actual"] == new["contribution"] - new["substitution"]
            assert old["trades"] - new["trades"] == v["dropped"] - v["added"]
        else:
            new = ledger[y]["scores"][k][c]
        totals = Counter()
        for r in v["rows"]:
            assert r["delta"] == (r["after"] or 0) - (r["before"] or 0)
            if r["kind"] == "extra":
                assert r["exit1"] is None and r["exit2"] >= r["entry"]
            elif r["kind"] == "lost":
                assert r["exit2"] is None and r["exit1"] >= r["entry"]
            else:
                assert r["exit1"] >= r["entry"] and r["exit2"] >= r["entry"]
            totals[r["kind"]] += r["delta"]
        assert new["net"] - old["net"] == sum(totals.values()) == v["delta"]
        assert totals["extra"] == v["extra"] and totals["lost"] == -v["lost"] and totals["changed"] == v["repriced"]
    a = trace(x, SPECS[POINTS[1]], c, year)
    b = trace(x, SPECS[POINTS[1]].without(PP), c, year)
    assert rebook(a, b, fill_change(a[0], b[0])) == records[y][c][POINTS[1] + ">without " + PP]


@pytest.mark.parametrize("n", [POINTS[1], POINTS[2], "AV.CA.HS.FL.YC.one", "HS.FL.one", "AV.HS.FL.YC.two"])
def test_weighted_marginals_equal_literal_order_averages_and_leave_one_out(n):
    x, cash, audit, records, *_ = inputs()
    markets, curves = enabled(x, SPECS[n], 2021, "stress")
    report = attribute(markets, curves)
    assert report == records["2021"]["stress"][n]
    sums = Counter()
    gain = Counter()
    for order in permutations(markets):
        for i, p in enumerate(order):
            prev = curves[tuple(q for q in markets if q in order[:i])]
            current = curves[tuple(q for q in markets if q in order[: i + 1])]
            for k in ("net", "dd"):
                sums[p, k] += current[k] - prev[k]
                gain[p, k] += current[k] > prev[k]
    for p, v in report.items():
        removed = audit["2021"]["stress"][n]["without"][p]
        assert v["net"]["last"] == removed["actual"]
        assert v["dd"]["last"] == cash["2021"]["scores"][n]["stress"]["dd"] - removed["dd"]
        for k in ("net", "dd"):
            assert sums[p, k] == v[k]["total"]
            assert gain[p, k] == v[k]["up"]


def test_all_allocation_sums_are_exact_in_fen_before_rounding():
    _, cash, _, records, *_ = inputs()
    for y, by_case in records.items():
        assert set(by_case) == set(CASES_USED)
        for case, accounts in by_case.items():
            assert set(accounts) == set(BOOKS)
            for n, t in accounts.items():
                w = next(iter(t.values()))["count"]
                for k in ("net", "dd"):
                    assert sum(v[k]["total"] for v in t.values()) == w * cash[y]["scores"][n][case][k]


@pytest.mark.parametrize("year", STARTS)
@pytest.mark.parametrize("c", BOTH)
def test_single_miss_does_not_fill_the_open_seat_retroactively(year, c):
    x, cash, _, _, _, result, _ = inputs()
    data = result[str(year)][c]
    assert len(data) == 43 and sorted(data) == members(cash)
    for n, t in data.items():
        v = cash[str(year)]["scores"][n][c]
        assert len(t["rows"]) == v["trades"]
        assert sum(r["original"] for r in t["rows"]) == v["net"]
        assert t["worst_tail"] == min(r["tail"] for r in t["rows"])
        assert all(q["difference"] == q["net"] - v["net"] for q in t["rows"])
    for n in (*POINTS, "AV", "CR"):
        s = SPECS[n]
        target = data[n]["rows"][data[n]["tail_worst"]]
        b = operate(x, s, c, first=year)
        start = x.days.index(target["when"])
        p = target["p"]
        k = next(key for q, key, r in s.rules if q == p)
        dropped = miss(x, p, start, k)
        modified = operate(dropped, s, c, first=year)
        i = b.days.index(target["when"])
        assert modified.net[:i] == b.net[:i]
        assert [o for o in b.orders if o.begin < i] == [o for o in modified.orders if o.begin < i]
        assert all(o.begin != i for o in modified.orders)
        assert modified.metric["net"] == target["net"] and summary(modified, True)["after_both"] == target["tail"]


def test_fixed_outage_reduces_attempts_without_filling_later_choices():
    x, _, _, _, _, _, options = inputs()
    times = [0] * len(x.days)
    outage = schedule_panel(options, times, [True] * len(x.days))
    assert quantiles([1, 10, 2, 0]) == [0, 1, 10]
    for n in BOOKS:
        b = operate(outage, SPECS[n], "stress")
        assert not b.orders and b.flow["empty"] > 0 and not any(b.net)
        assert sum(b.flow.values()) == 2 * b.signals
    assert sorted(TIMES) == ["base", "delay", "plus10", "plus5"]


def test_daily_shock_keeps_risk_and_cut_unchanged_in_all_products():
    x, _, _, _, _, _, options = inputs()
    times, gone = next(schedules())
    sched = schedule_panel(options, times, gone)
    counts = Counter()
    for p, seq in sched.signals.items():
        for i, row in enumerate(seq):
            for k, t in (row or {}).items():
                source = x.signals[p][i][k]
                assert all(t[key] == v for key, v in source.items() if key != "paths")
                expected = "empty" if gone[i] else source["paths"][TIMES[times[i]]]
                assert t["paths"]["base"] == expected
                counts["empty" if gone[i] else TIMES[times[i]]] += 1
    assert set(counts) == {"empty", *TIMES}


def test_reported_market_and_seat_events():
    _, _, _, _, bridges, missed, _ = inputs()
    c = bridges["2021"]["stress"]
    event = next(v for v in c[POINTS[1] + ">without " + PP]["rows"] if v["day"] == "2022-06-13")
    assert (event["p"], event["reason"], event["others"], event["delta"]) == (CF, "held", [PP], 1285780)
    assert {v["day"] for v in c["CA>CR"]["rows"] if v["kind"] == "changed"} == {
        "2023-07-25",
        "2024-07-17",
        "2026-03-18",
    }
    assert all(v["p"] == CU for v in c["CA>CR"]["rows"])
    event = [(r["p"], r["when"], r["tail"]) for r in missed["2023"]["stress"][POINTS[1]]["rows"] if r["tail"] <= 0]
    assert event == [(HOG, "2023-04-24", -677848)]
