"""Reconcile shared fills, July opportunity costs, cash and the independent omission ledger."""

from functools import lru_cache

import pytest

from protect_rules import DAYS, PP, CU, HOG, read, HERE
from protect_cross import FUNDED, STORE, SCOPE, STARTS, BOTH
from protect_book import panel, operate, summary
from protect_dependence import OUTPUT, members, miss, index, JULY
from protect_labels import table


@lru_cache(maxsize=1)
def evidence():
    x = panel()
    whole = read(STORE)["accounts"]
    tags = members(read(FUNDED))
    assert set(tags) == {n for n, r in whole.items() if r["gate"]["cost_and_tail"]}
    assert len(tags) == 6 and "SA-CFS-HS-two" in tags
    return x, tags, read(OUTPUT)


@pytest.mark.parametrize("y", STARTS)
@pytest.mark.parametrize("c", BOTH)
def test_one_replay_per_real_fill(y, c):
    x, names, val = evidence()
    a = val[str(y)][c]
    ledgers = []
    for n in names:
        spec = SCOPE[n]
        b = operate(x, spec, c, first=y)
        ledgers.append(index(b))
        v = a["members"][n]
        rows = v["rows"]
        assert len(rows) == len(b.orders) and v["positive"] == sum(t["net"] > 0 for t in rows)
        assert v["concentrated"] == sum(t["tail"] <= 0 for t in rows)
        assert sum(v["match"]["changes"].values()) == v["match"]["gain"]
        assert sum(v["match"]["revised"].values()) == sum(b.net)
        assert [t.leg.start for t in b.orders] == [r["entry"] for r in rows]
        for j in (v["july"], v["worst"]):
            r = rows[j]
            t = b.orders[j]
            pos = DAYS.index(r["when"])
            safe = x.signals[r["p"]][pos][t.key]["paths"]["base"]
            altered = miss(x, r["p"], pos, t.key)
            assert altered.signals[r["p"]][pos][t.key]["paths"]["base"] == "empty"
            assert x.signals[r["p"]][pos][t.key]["paths"]["base"] is safe
            check = summary(operate(altered, spec, c, first=y), True)
            assert (check["after_both"], check["net"]) == (r["tail"], r["net"])
        event = rows[v["july"]]
        assert event["when"] == JULY and event["p"] == CU and event["original"] > 0
        if y == 2023 and c == "stress":
            assert event["tail"] < 0 < event["net"]
    assert sorted(map(tuple, a["common"])) == sorted(set.intersection(*ledgers))
    assert a["union"] == len(set.union(*ledgers))
    assert sum(a["net"].values()) == sum(t[-1] for t in a["common"])
    assert a["net"][HOG] > 0


def test_crowding_changes_another_products_entry():
    x, _, _ = evidence()

    def audit(key):
        events = []
        b = operate(x, SCOPE[key], "stress", first=2023, journal=events)
        pp = next(t for t in b.orders if PP in t.products and b.days[t.begin] == "2024-07-08")
        order = next(row for row in events if row[0] == JULY and row[1] == CU)
        return b.days[pp.end], order[3]

    assert audit("SA-CFS-HS-two") == ("2024-07-10", "trades")
    assert audit("S2-CFS-HS-two") == ("2024-07-18", "held")


def test_export_alignment_and_scope():
    assert len(table(HERE / "cross.csv")) == 288
    assert len(table(HERE / "cross-removal.csv")) == 1440
    assert len(table(HERE / "cross-pairs.csv")) == 744
    assert len(table(HERE / "single-miss.csv")) == 4062
    assert len(table(HERE / "common-risk.csv")) == 24
    assert len(table(HERE / "skipped.csv")) == 356
    assert len(table(HERE / "pp-seat-effects.csv")) == 120
