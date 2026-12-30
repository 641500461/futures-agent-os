import numpy as np
from focus_rules import DAYS, PP
from focus_placebo import assignments, reference, replay, scalar


def proposal(i, side, risk, units):
    def path(amounts):
        return dict(
            start=i * 1440 + 630,
            end=(i + len(amounts) - 1) * 1440 + 885,
            reason="time",
            through=DAYS[i + len(amounts) - 1],
            costs=[[100, 100, 100, 100, 500, 500, 2]],
            marks=[[v] for v in amounts],
            worst=-50000,
            thin=0,
            gap=0,
            tie=0,
            margin=100000,
        )

    return dict(
        products=[PP],
        months=["DCE.pp2105"],
        side=side,
        reserve=100000,
        risk=risk,
        paths=dict(base=path(units), reverse=path([-units[0]])),
    )


def test_permutation_preserves_direction_by_year_and_filter_hit_rate():
    days = ["2021-01-01"] * 5 + ["2022-01-01"] * 4
    ev = [(i, dict(side=side), i % 2 == 0) for i, side in enumerate([-1, 1, 1, -1, -1, 1, -1, 1, -1])]
    m = assignments(days, ev, PP, 100)
    assert np.array_equal(m, assignments(days, ev, PP, 100))
    for group in (m[:5], m[5:]):
        assert np.all(group[:, 4:104].sum(0) == group[:, 0].sum())
        assert np.all((group[:, 4:104] != 0) == (group[:, 0:1] != 0))
        for side in (-1, 1):
            ix = group[:, 3] == side
            assert np.all((group[ix, 104:] != 0).sum(0) == (group[ix, 0] != 0).sum())


def test_risk_rechecked_after_loss_and_held_days_do_not_reopen():
    ev = [
        (0, proposal(0, 1, 149990, [-70000, -30000]), True),
        (1, proposal(1, -1, 100000, [95000]), True),
        (2, proposal(2, 1, 150000, [30000]), False),
        (3, proposal(3, 1, 190001, [50000]), True),
    ]
    m = assignments(DAYS[:5], ev, PP, 11)
    for case in ("base", "stress"):
        net, count = replay(ev, m, 1500, case)
        assert count[3] == 1
        for j in range(m.shape[1]):
            stats = scalar(DAYS[:5], ev, m[:, j], 1500, case)
            assert (net[j], count[j]) == (stats["net"], stats["trades"])


def test_rank_includes_ties_and_cannot_be_zero():
    values = np.array([100, 100, 101, 100])
    assert reference(100, values, values)["tail"] == 1.0
    assert reference(102, values, values)["tail"] == 0.2
