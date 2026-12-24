"""Confirm that the PP extension actually changes both clocks and remains fully charged."""

from types import SimpleNamespace
from medium_pp import periods
from medium_overlap import path_at, variant_offer, PP
from test_medium_book import leg, FIRST


def test_ordinal_stress_paths_are_not_base_substitutes():
    row = SimpleNamespace(
        paths={
            "h+fast": "band",
            "h+late_fast": leg([550]),
            "h-fast": leg([-90]),
            "h+early_fast": "empty",
            "h+far_fast": leg([12]),
            "h+coarse_fast": leg([52]),
        }
    )
    assert path_at(FIRST, row, 1, 5, "base") == "band"
    assert path_at(FIRST, row, 1, 5, "combined")["marks"] == [[550]]
    assert path_at(FIRST, row, 1, 5, "shorter") == "empty"
    assert path_at(FIRST, row, 1, 5, "longer")["marks"] == [[12]]
    assert path_at(FIRST, row, -1, 5, "reverse")["marks"] == [[-90]]
    assert path_at(FIRST, row, 1, 15, "quarter")["marks"] == [[52]]
    original = dict(risk=1500, reserve=150000, reverse_risk=1550, reverse_reserve=152000, side=1)
    x = variant_offer(PP, original, "reverse")
    assert x["risk"] == 1550 and x["reserve"] == 152000 and x["side"] == -1 and original["side"] == 1


def test_remove_best_quarters_and_preserve_all_cash_months():
    days = [f"2024-{m:02d}-01" for m in range(1, 13)] + ["2025-01-02"]
    data = [100, -30, 20, 0, 500, -210, 650, 1, 0, 0, 0, 0, -110]
    a = periods(days, data)
    assert a["worst"] == sum(data[1:]) and a["windows"] == 2
    assert a["drop_quarters"] == -110 and a["worst_begin"] == "2024-02" and a["worst_end"] == "2025-01"
