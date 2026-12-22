from copy import deepcopy
from decimal import Decimal

import pytest
from screen import aggregate, bootstrap, decide, pick, segments, unique_rows, read_rows
from futures_agent_os.agent_orchestration.bar_candidate import PULLBACK, BREAKOUT


def fake(net=40, day="2026-08-11", closed=True):
    trade = dict(
        status="CLOSED",
        net={str(k): str(net + 10 * (1 - k)) for k in range(3)},
        direction="LONG",
        exit="TIME",
        gap=False,
        delay_minutes=3,
        ambiguous=False,
        intrabar=False,
        exit_minute=15,
        time=day + "T09:30:00+08:00",
        opposite=dict(status="CLOSED", net={"1": str(-net)}),
    )
    arm = dict(
        candidates=int(closed),
        directions={"LONG": int(closed)},
        reasons={},
        trials={k: dict(trade=trade if closed else None, rejections={}) for k in ("60", "180", "240")},
    )
    return dict(
        trading_day=day,
        instrument="DCE.I2701",
        source_minutes=100,
        phase_minutes={"AM1": 100},
        slots=3,
        higher={"days": 5},
        ready=2,
        missing_ids=0,
        backwards=0,
        arms={PULLBACK: arm, BREAKOUT: deepcopy(arm)},
    )


def test_preselection_only_reads_training_dates_and_preserves_declines(tmp_path):
    group = tmp_path / "DCE.I2701"
    group.mkdir()
    (group / "2026-11-02.json").write_text("MUST NEVER BE READ")
    import json

    (group / "2026-08-11.json").write_text(json.dumps(fake()))
    assert len(read_rows(tmp_path, "DCE.I2701", ["2026-08-11"])) == 1
    with pytest.raises(ValueError):
        pick([fake(day="2026-11-02")])
    with pytest.raises(ValueError):
        unique_rows([fake(), fake()])
    assert pick([fake()] * 11)["eligible"] is False
    assert pick([fake()] * 12)["arm"] == PULLBACK
    other = fake(70)
    other["arms"][BREAKOUT] = fake(80)["arms"][BREAKOUT]
    assert pick([other] * 12)["arm"] == BREAKOUT
    assert pick([fake(-10)] * 12)["eligible"] is False


def test_aggregate_includes_flat_days_and_halts_on_unresolved():
    a, b = fake(), fake(-50)
    gap = fake(closed=False)
    gap["arms"][PULLBACK]["trials"]["180"]["trade"] = {"status": "UNRESOLVED"}
    stats = aggregate([a, fake(closed=False), b, gap, a], PULLBACK, 180)
    assert stats["closed"] == 2 and stats["unresolved"] == 1 and stats["halted_dates"] == 1
    assert Decimal(stats["net"]["1"]) == -10
    assert Decimal(stats["drawdown_cny"]) == 50
    assert stats["daily"] == ["40", "0", "-50", None, None]
    assert stats["win"] == 1
    assert bootstrap(["3"] * 25) == 3
    assert bootstrap(["0"] * 25) == 0


def test_segment_boundaries_and_no_promotion_with_one_bad_test_half():
    import json

    groups = segments(["2026-09-30", "2026-10-09", "2026-11-13", "2026-11-16", "2026-12-21"])
    assert list(map(len, groups)) == [1, 2, 2]
    assert json.loads(json.dumps(groups)) == groups
    train = [fake()] * 12
    a, b = [fake()] * 10, [fake()] * 10
    assert decide(pick(train), train, a, b)["status"] == "RESEARCH_PASS"
    for bad in ([fake(-1)] * 10, [fake()] * 9 + [fake(closed=False)], [fake(5)] * 10 + [fake(-50)]):
        assert decide(pick(train), train, a, bad)["status"] != "RESEARCH_PASS"


def test_display_distinguishes_a_halted_path_from_flat_or_zero_pnl():
    from screen import displayed_net

    assert displayed_net(aggregate([fake()], PULLBACK, 180, halted=True)) == "INTERRUPTED"
    assert displayed_net(aggregate([fake(closed=False)], PULLBACK, 180)) == "NO_CLOSED_TRADES"
    assert displayed_net(aggregate([fake(0)], PULLBACK, 180), "1") == "0"


@pytest.mark.parametrize("issue", ["coverage", "gap", "matched", "cap", "delay", "integrity"])
def test_holdout_requires_latency_controls_risk_and_data_integrity(issue):
    train = [fake()] * 12
    good = [fake()] * 12
    b = [fake() for _ in range(12)]
    x = b[-1]
    trade = x["arms"][PULLBACK]["trials"]["180"]["trade"]
    if issue == "coverage":
        for row in b[:2]:
            row["phase_minutes"]["AM1"] = 0
    elif issue == "gap":
        trade["gap"] = True
    elif issue == "matched":
        trade["opposite"] = {"status": "UNRESOLVED"}
    elif issue == "cap":
        trade["net"]["1"] = "-999"
    elif issue == "delay":
        x["arms"][PULLBACK]["trials"]["240"] = deepcopy(x["arms"][PULLBACK]["trials"]["240"])
        x["arms"][PULLBACK]["trials"]["240"]["trade"]["net"]["1"] = "-10000"
    elif issue == "integrity":
        x["missing_ids"] = 10
    assert decide(pick(train), train, good, b)["status"] != "RESEARCH_PASS"
