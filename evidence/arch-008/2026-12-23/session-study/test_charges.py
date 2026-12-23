"""Round-trip fees by side, commission basis, impact step and exchange day."""

import pytest
from session_source import costs
from fine_ledger import settlement
from session_reconcile import tariff, account
from session_ledger import FIXED, books_for
from test_learning import create


@pytest.mark.parametrize(
    "p,entry,delta",
    [
        ("SHFE.fu", 330000, 1000),
        ("DCE.lh", 1500000, -2500),
        ("DCE.i", 78000, -500),
        ("SHFE.cu", 7700000, 3000),
        ("DCE.y", 818000, 200),
        ("CZCE.CF", 1470000, 1500),
    ],
)
@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("old", [0, 1])
def test_pair_commission_reconstruction(p, entry, delta, side, old):
    days = ["2026-04-09", "2026-04-10"]
    fees = [*settlement(p, days, 0, old, entry, entry + delta, side), costs(p)[2]]
    tariff(p, days[0], days[old], side, side * delta * costs(p)[0].mult, fees)
    if p == "DCE.y" and old:
        assert fees[4:6] == [2000, 1000]
    fees[1] += 100
    with pytest.raises(ValueError, match="RATE"):
        tariff(p, days[0], days[old], side, side * delta * costs(p)[0].mult, fees)


def test_funded_replay_matches_each_cash_adjustment():
    books, _ = books_for("DCE.c", [create()], FIXED[0])
    for case, b in books.items():
        check = account("DCE.c", case, b)
        assert check["executions"] == 1 and check["net"] == b.metric["net"]
    books["base"].net[0] += 1
    with pytest.raises(ValueError, match="FINAL_NAV"):
        account("DCE.c", "base", books["base"])
