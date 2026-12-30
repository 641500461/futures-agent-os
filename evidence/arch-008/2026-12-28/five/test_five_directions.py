"""Directional omission is independent of the main verdict, future bars and previous positions."""

from __future__ import annotations
import pytest
from five_rules import DAYS, PP, read
from five_book import Panel
from five_directions import OUT, restrictions, merged, preference
from five_eval import BOTH


@pytest.mark.parametrize("x,y,side", [(1, 0, 1), (0, 1, -1), (3, 3, 0), (-3, -5, 0), (0, -1, 0), (8, 9, -1)])
def test_direction_score(x, y, side):
    assert preference(x, y) == side


def test_masks_drop_opposite_sign_or_entire_cash_year_only():
    dates = [next(d for d in DAYS if d.startswith(str(y))) for y in range(2022, 2027)]
    x = Panel(tuple(dates), {PP: [{"PT": {"side": s}, "B2": {"side": -s}} for s in (1, -1, 1, -1, 1)]})
    masks = restrictions(x, PP, "PT-1500")
    assert masks[1] == {(dates[i], PP) for i in (1, 3)}
    assert masks[-1] == {(dates[i], PP) for i in (0, 2, 4)}
    assert merged(masks, {2023: -1, 2024: 0, 2025: 1, 2026: 1}) == {(dates[i], PP) for i in (2, 3)}


def test_year_selection_matches_exactly_one_prior_direction():
    results = read(OUT)
    assert sum(map(len, results.values())) == 60
    for products in results.values():
        for pol in products.values():
            for y, chosen in pol["chosen"].items():
                prefix = pol["years"][y]
                assert int(prefix["through"][:4]) + 1 == int(y)
                assert chosen == preference(prefix["long"], prefix["short"])
                for c in BOTH:
                    outcome = pol["history"]["2023"]["yearly"][c]
                    if chosen == 0:
                        assert outcome["annual"][y] == outcome["counts"][y] == 0
                    if set(pol["chosen"].values()) <= {0, 1}:
                        assert outcome["short_net"] == 0 and outcome["long_net"] == outcome["net"]
                    if set(pol["chosen"].values()) <= {0, -1}:
                        assert outcome["long_net"] == 0 and outcome["short_net"] == outcome["net"]
    pt = results[PP]["PT-5000"]
    for q in ("long", "short", "yearly"):
        assert pt["history"]["2023"][q]["stress"]["after_both"] < 0
    assert pt["history"]["2021"]["short"]["stress"]["trades"] == 50
    assert pt["history"]["2021"]["short"]["stress"]["net"] == 862000
    assert pt["history"]["2023"]["yearly"] == pt["history"]["2023"]["short"]
