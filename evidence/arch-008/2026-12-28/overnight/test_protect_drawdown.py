"""Independently reconcile every published rolling loss count and drawdown duration to daily postings."""

from decimal import Decimal
from itertools import accumulate, groupby

from protect_book import panel, operate
from protect_rules import HERE, read
from protect_cross import STORE, SCOPE, PLAN
from protect_explain import FOCUS


def test_recovery_is_a_return_to_the_high_and_not_the_first_profitable_day():
    x = panel()
    old = read(STORE)["accounts"]
    table = (HERE / "README.md").read_text().split("| 方案 | 2021 至 2025 净额", 1)[1].split("\n\n", 1)[0]
    ids = [
        FOCUS,
        PLAN["probe"],
        *sorted(
            (n for n, v in old.items() if v["gate"]["cost_and_tail"]),
            key=lambda n: (n.split("-")[1], ("one", "two", "opposite").index(n.split("-")[-1])),
        ),
    ]
    assert len(ids) == 8
    for name, line in zip(ids, table.splitlines()[2:], strict=True):
        cells = [t.strip() for t in line.strip("|").split("|")]

        def amount(i):
            return Decimal(cells[i].replace("−", "-").replace(",", "")) * 100

        account = operate(x, SCOPE[name], "stress")
        pnl = account.net
        days = account.days
        assert len(pnl) == 1446
        assert sum(p for d, p in zip(days, pnl, strict=True) if d < "2026") == amount(1)
        assert sum(p for d, p in zip(days, pnl, strict=True) if "2025" <= d < "2025-07") == amount(2)
        cumulative = list(accumulate(pnl, initial=0))
        windows = [cumulative[i] - cumulative[i - 252] for i in range(252, len(cumulative))]
        assert len(windows) == 1195 and sum(v < 0 for v in windows) == int(cells[3])
        assert min(windows) == amount(4) == old[name]["metrics"]["stress"]["rolling"]["weakest"]
        water = list(accumulate(cumulative, max))
        declines = [idx for idx, (a, b) in enumerate(zip(cumulative[1:], water[1:], strict=True)) if a < b]
        runs = [list(items) for _, items in groupby(enumerate(declines), key=lambda q: q[1] - q[0])]
        longest = max(runs, key=len)
        recovery = longest[-1][1] + 1
        assert len(longest) == int(cells[5]) and days[recovery] == cells[6]
        assert cumulative[recovery + 1] >= water[recovery]
        if name in ("SA-CA-HS-two", "SA-CFS-HS-two"):
            assert (days[longest[0][1]], days[recovery - 1]) == ("2024-11-08", "2025-10-10")
