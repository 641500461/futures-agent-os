"""Holiday and weekend diagnostics are separate from the prespecified hypotheses."""

import pytest
import next_breaks as cues


@pytest.mark.parametrize(
    "a,b,holiday,friday",
    [
        ("2024-04-30", "2024-05-06", True, False),
        ("2024-04-26", "2024-04-29", False, True),
        ("2024-02-02", "2024-02-05", False, True),
        ("2024-04-29", "2024-04-30", False, False),
        ("2021-04-30", "2021-05-06", True, True),
    ],
)
def test_calendar_flags(a, b, holiday, friday):
    assert cues.skip(a, b) == {"H": holiday, "F": friday, "B": holiday or friday}


def test_nontrading_intervals():
    assert cues.seam(True, 900, 1260) == "exchange"
    assert cues.seam(True, 900, 6 * 1440 + 540) == "exchange"
    assert cues.seam(False, 60, 540) == "morning"
    assert cues.seam(False, 60, 2 * 1440 + 540) == "morning"
    assert cues.seam(False, 615, 630) == cues.seam(False, 690, 810) == "recess"
    with pytest.raises(ValueError):
        cues.seam(False, 565, 575)


def test_archive_coverage_before_recheck():
    signals = [len(cues.signals(n)) for n in range(24)]
    assert sum(signals) == 55 and signals.count(0) == 5
    assert cues.BLOCKS["B"] == cues.BLOCKS["H"] | cues.BLOCKS["F"]
    assert all(cues.DAYS[i][:4] == cues.DAYS[i + 1][:4] for i in cues.BLOCKS["B"])
