"""Regression tests for cash attribution, strict annual decisions, synchronized execution and omissions."""

from collections import Counter
from functools import lru_cache
from itertools import product
import pytest
from transfer_rules import (
    STARTS,
    BOTH,
    DAYS,
    TARGET,
    TRIPLE,
    WITH_CU,
    WITHOUT_HOG,
    WINDOWS,
    PARENTS,
    BENCH,
    SPECS,
    CU,
    HOG,
    PP,
    CF,
    PAIRS,
    COPPER,
    TIMES,
    with_copper,
    read,
    build,
)
from transfer_eval import CASH, RESULT, PAIR
from transfer_audit import AUDIT, BRIDGE, EXITS
from transfer_calendar import OUTPUT as FUTURE, select, episode, training
from transfer_misses import OUTPUT as MISSED
from transfer_windows import OUTPUT as WINDOWS_DATA
from transfer_mixed import OUTPUT as MIXED, COMPARED, MODES, N, aggregate, effects
from transfer_influence import OUTPUT as EXCLUSIONS
from balance_calendar import bounded
from protect_eval import verdict
from protect_book import operate


@lru_cache(maxsize=1)
def funds():
    return read(CASH), read(AUDIT), read(BRIDGE), read(PAIR), read(EXCLUSIONS), read(RESULT)["accounts"]


def test_primary_gates():
    ledger, _, _, _, _, accounts = funds()
    assert len(accounts) == 143 and all(verdict(a) == a["gate"] for a in accounts.values())
    assert not any(a["gate"]["full"] for a in accounts.values())
    assert not any(a["gate"]["restart_family"] for a in accounts.values())
    assert Counter(SPECS[n].group for n, a in accounts.items() if a["gate"]["cost_and_tail"]) == {
        "five": 28,
        "four": 21,
        "hog": 4,
        "three": 3,
        "metal": 3,
        PP: 1,
    }
    assert [n for n in accounts if SPECS[n].group == PP and accounts[n]["gate"]["cost_and_tail"]] == ["AV"]
    assert sum(v["totals"]["fills"] for v in ledger.values()) == 468295
    assert [ledger[y]["totals"]["books"] for y in ("2021", "2023")] == [2431, 2431]


@pytest.mark.parametrize("year,c", product(STARTS, BOTH))
def test_full_pair_reconciliation(year, c):
    ledger, _, bridge, cmp, influence, _ = funds()
    y = str(year)
    for kind, a, b in PAIRS:
        k = a + ">" + b
        r = cmp[y][k][c]
        first, new = [ledger[y]["scores"][n][c] for n in (a, b)]
        assert r["delta"] == new["net"] - first["net"] == r["gross"] - r["costs"]
        assert r["dd"] == new["dd"] - first["dd"]
        assert sum(r["annual"].values()) == r["delta"] == sum(row["delta"] for row in bridge[y][c][k]["rows"])
        assert set(r["annual"]) == set(first["annual"])
        z = influence[y]["segments"][c][k]
        assert z["after"] == r["after_year"] - sum(z["drop"].values())
        assert all(d[:4] != z["best"] for d in z["drop"])
        assert sum(z["blocks"].values()) == r["delta"]
        assert len(r["bounds"]) == (3 if r["delta"] > 0 else 0)
        assert cmp[y][k]["question"] == kind


@pytest.mark.parametrize("y,c", product(("2021", "2023"), BOTH))
def test_hog_allocation_against_three(y, c):
    ledger, audit, *_ = funds()
    for n in (TARGET, *WINDOWS[8:11]):
        v = audit[y][c][n]
        z = v["hog"]
        f = v["without"][HOG]
        base = ledger[y]["scores"][n][c]["net"]
        assert f["net"] == ledger[y]["scores"][TRIPLE][c]["net"]
        assert f["actual"] == base - f["net"] == f["contribution"] - f["substitution"]
        assert sum(z["months"].values()) == z["total"] == f["contribution"]
        assert z["remaining"] == base - sum(max(0, k) for k in z["months"].values())
        assert v["help"]["months"]["loss"] == sum(i < 0 for i in z["months"].values())


def test_oil_same_entry_and_reallocation():
    original = read(EXITS)
    for y, by_cost in original.items():
        for c, items in by_cost.items():
            assert len(items) == 58
            for k, v in items.items():
                assert sum(t["after"] - t["before"] for t in v["rows"]) == v["fixed"]
                assert v["total"] == v["fixed"] + v["allocated"]
                assert v["allocated"] == sum(v["other"].values()) + v["oil_added"] + v["oil_removed"]
                assert v["total"] == funds()[3][y][k][c]["delta"]
    v = original["2021"]["stress"][BENCH + ">" + TARGET]
    assert (v["baseline"], v["changed"]) == (25, 10)
    assert (v["fixed"], v["allocated"], v["total"]) == (189000, -138978, 50022)
    assert v["other"] == {PP: -19400, CF: -38440, HOG: -81138}


def test_rolling_not_an_additional_terminal_return():
    ledger = funds()[0]["2021"]["daily"]
    windows = read(WINDOWS_DATA)
    assert set(windows) == set(WINDOWS)
    for n in WINDOWS:
        for c in BOTH:
            v = windows[n][c]
            net = ledger[n][c]["net"]
            assert len(v["observations"]) == 1195
            assert all(
                a == sum(net[i : i + 252]) and t <= z and (h or t == z)
                for i, (a, z, t, h, j) in enumerate(v["observations"])
            )
            assert v["summary"]["reserved"]["loss"] == sum(v[2] < 0 for v in v["observations"])
    assert [
        windows[n]["stress"]["summary"]["reserved"]["loss"] for n in (TARGET, BENCH, TRIPLE, WITH_CU, WINDOWS[8])
    ] == [6, 4, 227, 5, 219]


def test_single_misses_and_identification():
    q = read(MISSED)
    assert sum(len(v["rows"]) for z in q.values() for v in z["stress"].values()) == 5691
    for yr in ("2021", "2023"):
        for n, v in q[yr]["stress"].items():
            rows = v["rows"]
            assert len(set(z["when"] for z in rows)) == len(rows)
            ledger = funds()[0][yr]["scores"][n]["stress"]
            assert all(z["difference"] == z["net"] - ledger["net"] for z in rows)
            if n in WINDOWS:
                assert v["scope"] == "all" and len(rows) == ledger["trades"]
            else:
                assert v["scope"] == "copper" and all(t["p"] == CU for t in rows)
            if "copper" in v:
                assert v["copper"]["count"] == sum(z["p"] == CU for z in rows)
    v = q["2023"]["stress"][TARGET]
    assert v["rows"][v["worst"]]["when"] == "2026-03-16"
    assert v["rows"][v["tail_worst"]]["when"] == "2023-04-24"
    assert v["worst_net"] == 10012600 and v["worst_tail"] == -173668


def test_copper_exclusions_are_separate_from_deleting_net_contributions():
    data = funds()[4]
    for parent in PARENTS:
        surviving = {
            k
            for k in COPPER
            if k != "CFS"
            and all(
                data[y]["exclusions"][c][with_copper(parent, k)]["both"]["delta"] > 0
                for y in ("2021", "2023")
                for c in TIMES
            )
        }
        assert surviving == ({"CWY", "CDY", "CGH", "C2", "CDn"} if "HS" not in parent else set())
        assert not any(
            data["2023"]["segments"]["stress"][parent + ">" + with_copper(parent, k)]["after"] > 0 for k in COPPER
        )
    y = data["2023"]["exclusions"]["stress"]
    assert y[WITH_CU]["original"] == 90882 and y[WITH_CU]["both"]["delta"] == -1632916
    assert y[WITHOUT_HOG]["original"] == 3224282 and y[WITHOUT_HOG]["both"]["delta"] == -294336


def test_calendar_is_prefix_only_and_selection_is_exact():
    z = read(FUTURE)
    x, _ = build()
    for year, f in z.items():
        last = DAYS.index(f["start"])
        assert f["training_end"] == DAYS[last - 1] and f["training_end"] < year
        assert f["start"][:4] == f["end"][:4] == year
        assert all(p["strict"] is None for p in f["picks"].values())
        assert f["picks"] == {k: select(v) for k, v in f["train"].items()}
        assert len(f["picks"]) == 8 and len(f["test"]) == 5
        i = next((i for i, d in enumerate(DAYS) if d > f["end"]), len(DAYS))
        test = bounded(x, last, i)
        n = with_copper(TRIPLE, "CGH")
        b = operate(test, SPECS[n], "stress")
        assert b.metric["net"] == f["test"]["stress"][CU + ":" + TRIPLE][n]["after"]
    train, picks = training(bounded(x, 0, DAYS.index(z["2023"]["start"])), 2023)
    assert picks == z["2023"]["picks"] and train == z["2023"]["train"]


@pytest.mark.parametrize("change", ({"annual": {"a": 0}}, {"score": 0}, {"ex_best": 0}, {"clean": False}, {"fills": 9}))
def test_strict_selection_and_incremental_drawdown(change):
    base = dict(clean=True, fills=10, annual={"a": 10}, score=5, ex_best=1)
    assert select({"z": base, "a": base})["strict"] == "a"
    assert select({"a": {**base, **change}})["strict"] is None
    assert episode([-2, 1, 5, -4, -2, 3]) == 6 and episode([-10, 8, 2, 1]) == 10


def test_mixed_shared_path_and_outcomes():
    v = read(MIXED)
    assert len(COMPARED) == 29 and tuple(MODES) == ("never", "one_in_ten") and N == 1024
    assert sum(len(r) for period in v.values() for w in period.values() for r in w["paths"].values()) == 65536
    for y, m in v.items():
        for k, z in m.items():
            assert set(z["summary"]) == set(WINDOWS)
            assert len(z["changes"]) == len(COMPARED)
            for n in WINDOWS:
                assert aggregate(z["paths"][n]) == z["summary"][n]
            for a, b in COMPARED:
                assert effects(z["paths"][a], z["paths"][b]) == z["changes"][a + ">" + b]
    key = BENCH + ">" + TARGET
    assert [v[str(y)][m]["changes"][key]["net"]["up"] for y in STARTS for m in MODES] == [727, 687, 1024, 1019]
