"""Reproduce the reported mechanisms from admissions and realized ledgers, without selecting any new strategy."""

from collections import Counter
from functools import lru_cache
import pytest

from protect_rules import PP, CU, DAYS, read
from protect_missed import mask
from protect_book import SPECS, panel, operate, summary
from protect_diagnostics import gap_parts
from protect_cross import STORE, SCOPE


@lru_cache(maxsize=1)
def book_data():
    return panel()


@pytest.mark.parametrize("tier", [1500, 5000])
def test_pp_reprice_only_or_gain_from_new_admission(tier):
    x = book_data()
    flows = []
    earlier = operate(x, SPECS[PP, f"S2-{tier}"], "stress", journal=flows)
    later = operate(x, SPECS[PP, f"SA-{tier}"], "stress")
    previously = {row[0]: row[3] for row in flows}
    orig = {earlier.days[t.begin]: t.priced.net for t in earlier.orders}
    changed = Counter()
    values = Counter()
    for t in later.orders:
        day = later.days[t.begin]
        why = previously[day]
        changed[why] += 1
        values[why] += t.priced.net - orig.get(day, 0)
    assert sum(values.values()) == later.cash - earlier.cash
    assert (changed["held"], values["held"]) == (7, 101200)
    if tier == 1500:
        assert (changed["budget"], values["budget"]) == (1, 168600)
        assert (changed["trades"], values["trades"]) == (49, -121500)
    else:
        assert (changed["budget"], values["budget"]) == (0, 0)
        assert (changed["trades"], values["trades"]) == (50, -220000)
    cutoff = mask(x, {PP: {DAYS.index("2021-10-22")}})
    base = operate(cutoff, SPECS[PP, f"S2-{tier}"], "stress")
    fixed = operate(cutoff, SPECS[PP, f"SA-{tier}"], "stress")
    assert (sum(base.net), sum(fixed.net)) == (594900, 574600)


def test_copper_overnight_versus_structural_stop():
    x = book_data()

    def lookup(name, day):
        b = operate(x, SPECS[CU, name + "-5000"], "stress")
        return next(t for t in b.orders if b.days[t.begin] == day)

    stop = lookup("B0", "2025-03-05")
    fixed = lookup("CFX", "2025-03-05")
    guard = lookup("GN", "2025-03-05")
    assert stop.priced.net == -542748 and -stop.priced.net > stop.cap
    assert sum(r["over"] for r in gap_parts(stop)) == 195000
    assert fixed.priced.net == guard.priced.net == -141568 and fixed.leg.reason == guard.leg.reason == "stop"
    assert not fixed.leg.carry
    denied = lookup("GN", "2023-01-05")
    held = lookup("CFX", "2023-01-05")
    assert held.priced.net == -551466 and denied.priced.net == -64626
    assert denied.leg.reason == "guard" and not denied.leg.carry and held.leg.carry


def test_representative_two_slot_concentration():
    x = book_data()
    n = "SA-CFS-HS-two"
    saved = read(STORE)["accounts"][n]
    b = operate(x, SCOPE[n], "stress")
    m = summary(b, True)
    assert m == saved["metrics"]["stress"] and m["rolling"]["weakest"] == -1329002
    assert all(v > 0 for v in m["annual"].values()) and m["rolling"]["positive"] < m["rolling"]["count"]
    assert saved["gate"]["cost_and_tail"] and not saved["gate"]["full"]
    assert "stress_family" in saved["gate"]["failed"]
