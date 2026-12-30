"""Checks for time attribution on frozen results. No thresholds return to the selector."""

from types import SimpleNamespace
from swing_duration import underwater, windows, parts


def test_a_flat_day_extends_underwater_time_until_the_full_loss_is_recovered():
    assert underwater([0, 20, -1, 0, -5, 6, -3, 3]) == (3, 2, 4, 0)
    assert underwater([-1, 1, 0, -1, 0]) == (2, 3, 4, 2)
    assert underwater([0] * 8) == (0, None, None, 0)
    assert underwater([2, -2, 2, -1]) == (1, 1, 1, 1)


def test_overlapping_twelve_month_intervals_include_inactive_months_and_exclude_partial_endpoints():
    months = [f"{2021 + i // 12}-{i % 12 + 1:02d}" for i in range(72)]
    series = {m: 0 for m in months}
    series["2021-04"] = series["2026-12"] = -100000
    series["2021-05"] = 1
    series["2026-11"] = -2
    full = windows(series)
    assert len(full) == 56
    assert full[0] == ("2021-05", "2022-04", 1)
    assert full[-1] == ("2025-12", "2026-11", -2)
    assert all(x == 0 for a, b, x in full[1:-1])
    assert len(windows({m: v for m, v in series.items() if m >= "2023-01"})) == 36
    assert len(windows({m: v for m, v in series.items() if m >= "2024-01"})) == 24


def test_subsequent_days_count_only_the_real_holding_and_leave_early_exit_costs_on_entry_day():
    def ticket(begin, values):
        return SimpleNamespace(
            begin=begin, end=begin + len(values) - 1, priced=SimpleNamespace(pnl=values, net=sum(values))
        )

    b = SimpleNamespace(
        net=[10, -1, -2, 0, -3, 1, 3, 0], orders=[ticket(0, [10, -1, -2]), ticket(4, [-3]), ticket(5, [1, 3])]
    )
    assert parts(b) == (3, 2, 3, 8, 0)
