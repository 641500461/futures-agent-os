"""Preserve family sizes, restart calendar and veto conditions independent of realized returns."""

from types import SimpleNamespace
import pytest

import protect_eval as ev
from protect_book import SPECS, SCENARIOS, FIVE, CHALLENGES


def test_precommitted_families():
    assert ev.FAMILIES == {"products": 76, "portfolios": 128, "accounts": 178}
    assert len(set(map(tuple, ev.ENTRY_COMP))) == 64
    assert all((FIVE, k) in SPECS for q in ev.ENTRY_COMP for k in q)
    assert len(ev.STARTS) == len(ev.BOTH) == 2


def test_block_size_and_family_no_calendar_padding(monkeypatch):
    trace = []

    def run(paths, w, draws, size, limit, *, pace):
        trace.append((len(paths), w, draws, size, limit, len(paths[0])))
        return {i: {"width": w} for i in paths}

    monkeypatch.setattr(ev, "synchronized", run)
    paths = {0: [1] * 400, 1: [1] * 400, 2: [0] * 400, 3: [-1] * 400}
    rows = ev.sample(paths, 4, 400)
    assert len(trace) == 3 and trace[1] == (1, 20, 200000, 4, 5000, 400)
    assert rows[2] == rows[3] == [] and rows[0] == rows[1] and len(rows[0]) == 3
    with pytest.raises(ValueError, match="NO_PADDING"):
        ev.sample(paths, 3, 400)
    with pytest.raises(ValueError, match="NO_PADDING"):
        ev.sample(paths, 4, 401)


def test_matched_book_differences_include_added_entries():
    def toy(legs):
        t = [SimpleNamespace(begin=0, priced=SimpleNamespace(net=v)) for v in legs]
        net = sum(legs)
        return SimpleNamespace(
            net=[net, 0],
            cash=10000 + net,
            orders=t,
            days=["2024-01-08", "2024-01-09"],
            metric={"fee": len(t), "slip": 0, "gross": net + len(t), "dd": 0},
        )

    z, m = ev.aligned(toy([30]), toy([38, 21]))
    assert z["delta"] == 29 == sum(m) == z["annual"]["2024"]
    assert z["ex3"] == 0 and z["gross"] == 30 and z["trades"] == 1


def ideal():
    def score():
        return dict(
            net=1, after_both=3, breach=0, over_cap=0, margin_call=0, margin_days=0, cohort_over=0, incomplete=0
        )

    def bound():
        return [dict(low=3, corrected=2, joint=1) for _ in range(3)]

    return dict(
        metrics={c: score() for c in SCENARIOS},
        recent={c: score() for c in SCENARIOS},
        bounds={},
        recent_bounds={c: bound() for c in ev.BOTH},
    )


def test_joint_calendar_and_tail_can_veto_even_if_prior_gates_pass(monkeypatch):
    monkeypatch.setattr(
        ev,
        "previous",
        lambda *args: dict(full=True, strict_economic=True, stress_ending=True, restarted=True, failed=[]),
    )
    assert ev.verdict(ideal())["full"]
    for c in CHALLENGES:
        row = ideal()
        row["metrics"][c]["net"] = 0
        assert ev.verdict(row)["failed"] == ["other_entries"]
    q = ideal()
    q["recent"]["stress"]["after_both"] = -100
    q["metrics"]["delay"]["cohort_over"] = 1
    q["recent_bounds"]["base"][0]["joint"] = 0
    g = ev.verdict(q)
    assert (
        not g["full"]
        and not g["cost_and_tail"]
        and set(g["failed"]) == {"restart_tail", "joint_funding", "restart_strong"}
    )
