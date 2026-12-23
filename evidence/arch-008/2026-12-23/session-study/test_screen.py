"""The historical screen must reject lucky years, tail events and invalid cash paths."""

from __future__ import annotations
from copy import deepcopy
import pytest
from session_source import read, STUDY, CASES
from session_eval import gates, quantiles
from swing_statistics import lower_bound
from watch_history import longest
from weekly_priority import NAMES


def metrics():
    return {
        c: dict(
            net=8500 if c != "reverse" else -3800,
            annual=dict.fromkeys(map(str, range(2021, 2027)), 1400),
            counts=dict.fromkeys(map(str, range(2021, 2027)), 8),
            halves=dict.fromkeys(range(12), 700),
            trades=48,
            ex3=4900,
            breach=0,
            margin_call=False,
            over_cap=0,
            incomplete=False,
        )
        for c in CASES
    }


def bounds():
    return [dict(width=w, low=3100, corrected=100, joint=15) for w in (10, 20)]


def test_all_screen_thresholds_are_binding():
    m = metrics()
    assert gates(m, "fixed", bounds())["strong"]
    for case, key, value in (
        ("stress", "ex3", -1),
        ("thin", "net", -1),
        ("base", "trades", 29),
        ("delay", "incomplete", True),
        ("combined", "breach", 1),
    ):
        sample = deepcopy(m)
        sample[case][key] = value
        assert not gates(sample, "fixed", bounds())["pre"]
    q = bounds()
    q[1]["joint"] = -1
    assert gates(m, "fixed", q)["family"] and not gates(m, "fixed", q)["strong"]
    assert not gates(m, "fixed", [])["strong"]
    m["base"]["annual"]["2026"] = 5300
    assert "concentration" in gates(m, "fixed", bounds())["failed"]


def test_annual_diagnostic_and_fitted_gate_are_not_fixed():
    m = metrics()
    for t in m.values():
        for k in ("2021", "2022"):
            del t["annual"][k]
            del t["counts"][k]
    assert gates(m, "ridge", bounds())["strong"]
    assert not gates(m, "annual", bounds())["strong"]
    m["base"]["counts"]["2023"] = 1
    assert "frequency" in gates(m, "ridge", bounds())["failed"]


@pytest.mark.parametrize("n", [40, 42])
def test_rolling_distribution_reproduces_a_second_implementation(n):
    values = [int((i * i) % 33 - 15) for i in range(n)]
    here = quantiles(values, 10, [3, 1], draws=20000)
    other = lower_bound(values, 10, [3, 1], 150, draws=20000)
    wider = lower_bound(values, 10, [3, 1], 1000, draws=20000)
    assert all(here[k] == other[k] for k in ("width", "draws", "low", "corrected", "below"))
    assert here["joint"] == wider["corrected"]


def test_three_historical_contexts_are_separate():
    assert longest([True, False, True, True, False, True]) == 2
    evidence = read(STUDY / "watch-history.json")
    assert set(evidence["records"]) == set(NAMES) and evidence["scored_forward_days"] == 0
    for name, expected in zip(NAMES, ((40, 30, 3, 615000), (76, 25, 6, 632760), (60, 18, 9, 1758672)), strict=True):
        data = evidence["records"][name]["base"]
        assert (data["entries"], data["max_empty"], data["trade_losses"], data["all_through_monday"]["net"]) == expected
        assert data["weeks"] == 311 and data["windows"] == 260
