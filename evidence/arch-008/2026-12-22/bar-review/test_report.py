"""Synthetic examples exercise the report calculation without writing any report."""

from copy import deepcopy
import json

import pytest

from compare_source import compare
from report import page, fmt, trial_rows, assemble, NAMES, markdown, same_signal
from screen import decide, pick
from test_screen import fake


def test_only_matching_trigger_and_side_enter_timing_diagnostic():
    fast = dict(direction="LONG", time="10-08 09:10:03", net={"1": "23.05"})
    main = dict(fast, net={"1": "-16.95"})
    other_time = dict(main, time="10-08 09:20:03")
    other_side = dict(main, direction="SHORT")
    stats = same_signal([fast] * 5 + [None], [main, other_time, other_side, fast, 0, main])
    assert stats == dict(count=2, fast="46.10", main="6.10", better=1, same=1, worse=0)
    assert same_signal([fast], [other_time])["fast"] is None


def test_ledger_does_not_backfill_unresolved_and_enforces_every_cost_total():
    arm = "PULLBACK_RESUME"
    rows = [fake(), fake(closed=False), fake(), fake()]
    path = dict(daily=["40", "0", None, None], closed=1, net={"0": "50", "1": "40", "2": "30"})
    result = trial_rows(rows, arm, "180", path)
    assert result[0]["net"] == path["net"] and result[1:] == [0, None, None]
    path["net"]["2"] = "31"
    with pytest.raises(ValueError, match="LEDGER_TOTAL"):
        trial_rows(rows, arm, "180", path)


def test_comparison_preserves_duplicates_and_distinguishes_source_from_derived():
    a = dict(
        instrument="DCE.I2701",
        trading_day="2026-12-17",
        minute_sha256="a",
        prior_sha256="b",
        arms={},
        source_minutes=100,
    )
    assert compare(a, a)["fields_with_differences"] == []
    b = compare(a, dict(a, minute_sha256="b"))
    assert b["same_trials"] and not b["same_stream"]
    assert compare(a, dict(a, source_minutes=99))["fields_with_differences"] == ["source_minutes"]
    with pytest.raises(ValueError):
        compare(a, dict(a, instrument="DCE.C2701"))


def test_local_report_has_exact_data_no_quote_rows_or_external_assets():
    train = [fake(day="2026-08-11")] * 65
    first = [fake(day="2026-10-09")] * 27
    last = [fake(day="2026-12-17", net=-55)] * 26
    selection = pick(train)
    d = decide(selection, train, first, last)
    checks = dict(raw_count=5000, no_phase_minutes=[], test_after_daily_cap={k: 0 for k in ("180", "60", "240")})
    retained = dict(rounds=5, old={"DEFER": 5}, most_minutes=24, most_daily=0, both=0)
    aligned = dict(cohort={"on_time": 2, "on_time_defer": 1}, old_at_timely_hits={"DEFER": 1})
    for phase in ["test", "first", "second"]:
        d[phase]["ready"] = d[phase]["slots"] = d[phase]["candidates"]
    series = [assemble(n, train + first + last, selection, d, checks, retained, aligned) for n in NAMES]
    data = dict(
        dates=[r["trading_day"] for r in first + last],
        series=series,
        passed=0,
        train_eligible=10,
        minutes=50000,
        inputs=50,
    )
    before = deepcopy(data)
    rendered = page(data)
    assert data == before
    assert "__VERIFIED_DATA__" not in rendered and "quote_records" not in rendered
    assert (
        "script src=" not in rendered
        and "fetch(" not in rendered
        and "http://" not in rendered.replace("http://www.w3.org/2000/svg", "")
    )
    embedded = json.loads(rendered.split('id="data">')[1].split("</script>")[0])
    assert embedded == data and len(series) == 10
    assert "53 / −350.00" in markdown(data)
    for v in series:
        assert v["ready"] == v["votes"] + v["minute"] + v["pattern"] + v["cost_misses"] + v["candidates"]
    d["test"]["reasons"]["NO_TWO_FRAME_MAJORITY"] = 2
    with pytest.raises(ValueError, match="TRIGGER_ACCOUNTING"):
        assemble("DCE.I2701", train + first + last, selection, d, checks, retained, aligned)
    assert fmt("-0.005") == "−0.01" and fmt(None) == "—"


def test_post_halt_day_must_not_show_zero_or_carry_into_selection():
    from report import net, interrupted
    from screen import aggregate

    day = fake()
    gap = fake()
    gap["arms"]["PULLBACK_RESUME"]["trials"]["180"]["trade"] = {"status": "UNRESOLVED"}
    path = aggregate([day, gap, day], "PULLBACK_RESUME", 180)
    assert path["closed"] == 1 and path["halted_dates"] == 1
    assert interrupted(path) and net(path) is None
    fresh = aggregate([day], "PULLBACK_RESUME", 180)
    assert net(fresh) == "40"
    assert net(aggregate([day], "PULLBACK_RESUME", 180, halted=True)) is None


def test_match_keeps_calendar_cutoffs_early_records_and_duplicates_separate():
    from compare_source import CHECKS, match

    d = CHECKS[0]
    sample = dict(day=d, boundary="A", early=False, old="DEFER")
    rows = [
        sample,
        sample,
        dict(sample, early=True),
        dict(sample, old="NO_TRADE"),
        dict(sample, boundary="B"),
        dict(sample, boundary="C"),
        dict(sample, day="2026-12-22"),
    ]
    records = match(rows, {(d, "A"): "LONG", (d, "B"): "UNAVAILABLE"})
    items = records["cohort"]
    assert items["timely_hits"] == 3 and items["raw_hits"] == 4 and items["unique_timely_hits"] == 1
    assert items["outside_dates"] == items["outside_grid"] == items["missing"] == 1
    assert records["old_at_timely_hits"] == {"DEFER": 2, "NO_TRADE": 1}
