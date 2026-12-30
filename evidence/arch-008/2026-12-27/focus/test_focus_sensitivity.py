from focus_rules import HOG, PP, CU
from focus_sensitivity import charge, adjusted, calendar_signs


def test_trading_day_tariff_boundaries_with_rounding_and_slippage():
    assert charge(HOG, "2023-05-23", True, True, 399) == 798
    assert charge(HOG, "2023-05-24", True, False, 399) == 399
    assert charge(HOG, "2023-05-24", False, False, 399) == 200
    assert charge(CU, "2021-05-17", True, False, 321) == 161
    assert charge(CU, "2021-05-18", True, False, 321) == 321
    assert charge(CU, "2021-05-17", True, True, 321) == 321
    assert charge(PP, "2023-05-24", True, False, 100) == 100
    e = {
        "products": [HOG],
        "paths": {"base": {"through": "2023-05-24", "costs": [[101, 101, 102, 103, 8000, 8000, 2]]}},
    }
    new = adjusted(HOG, "2023-05-23", e)
    assert new["paths"]["base"]["costs"] == [[101, 51, 102, 52, 8000, 8000, 2]]
    assert e["paths"]["base"]["costs"][0][1] == 101


def test_prior_month_voting_never_reads_an_incomplete_or_future_year():
    seen = []

    def prior(y):
        seen.append(y)
        assert y < 2024
        return {m: None if m == 1 and y < 2023 else (-5 if y < 2023 else 0) for m in range(1, 13)}

    votes = calendar_signs(2024, prior)
    assert seen == [2021, 2022, 2023]
    assert votes["2024-01"] == dict(observations=1, up=0, down=0, direction=0)
    assert votes["2024-02"] == dict(observations=3, up=0, down=2, direction=-1)
    assert calendar_signs(2023)["2023-01"]["observations"] == 1
