from dataclasses import replace

import pytest

from intervals import Leg
from replay import components, drawdown, ledger, replay
from signals import BOOK, CANDIDATES, choices, Snapshot, snapshots, propose
from sources import PRODUCTS


def label(profit=10000, **overrides):
    # Entry uses 100 fen in commissions and 200 fen in slippage.
    # Exit uses 0 on same day and 100 otherwise.
    rec = Leg(profit, 300, 300, 500, 500, 300, 500, 200, 200, 0, 0, 0, 0, min(0, profit) - 200, 7000, 0)
    return rec._replace(**overrides)


def rows(count, switch=None):
    book = {}
    previous = None
    for j in range(count):
        s = "DCE.m2605" if switch is None or j < switch else "DCE.m2609"
        prior = {"SW": [label()] * 4, "ON": [label()] * 4, "contract": previous, "days_hash": str(j - 1)}
        today = {"AD": [label(early=1, charge_out=200, heavy_out=400)] * 4}
        book[f"2026-01-{j + 1:02}"] = dict(
            contract=s, day=[75, 60, 90], moves=today, days_hash=str(j), from_prior=prior
        )
        previous = s
    return book


def test_carry_without_spurious_roundtrips():
    tr = replay("DCE.m", "SW", rows(4), [1] * 4)
    assert [(s.enter, s.exit) for s in tr.steps] == [(True, False), (False, False), (False, True)]
    lg = ledger(tr)
    assert lg.daily == [-300, 10000, 10000, 9700]
    assert lg.metrics["net"] == 29400 and lg.metrics["trades"] == 1
    assert lg.metrics["fees"] == 200 and lg.metrics["slip"] == 400
    assert lg.deals[0]["length"] == 3 and lg.deals[0]["start"] == "2026-01-01" and lg.deals[0]["end"] == "2026-01-04"
    assert ledger(tr, "stress").metrics["net"] == 28800


def test_roll_closes_old_and_charges_reentry():
    tr = replay("DCE.m", "SW", rows(4, switch=2), [1] * 4)
    assert [(s.enter, s.exit) for s in tr.steps] == [(True, False), (False, True), (True, True)]
    lg = ledger(tr)
    assert [d["symbol"] for d in lg.deals] == ["DCE.m2605", "DCE.m2609"]
    assert lg.metrics["fees"] == 400 and lg.metrics["slip"] == 800
    assert lg.metrics["issues"]["roll_exit"] == 1
    assert lg.daily == [-300, 10000, 9400, 9700]


def test_side_switch_and_final_close():
    tr = replay("DCE.m", "SW", rows(4), [1, -1, 0, 1])
    assert len(tr.steps) == 2 and tr.steps[0].exit and tr.steps[1].enter
    assert ledger(tr).daily == [-300, 9400, 9700, 0]
    assert tr.steps[0].s == 1 and tr.steps[1].s == -1


def test_early_stop_after_hold_uses_carried_fee():
    panel = rows(4)
    panel["2026-01-03"]["from_prior"]["SW"][0] = label(-2000, early=1, stopped=1, charge_out=200, heavy_out=400)
    tr = replay("DCE.m", "SW", panel, [1, 1, 1, 0])
    assert tr.steps[1].j == 1 and tr.steps[1].exit and not tr.steps[1].enter
    assert components("DCE.m", tr.steps[1], "project") == (0, 100, 0, 200)
    assert ledger(tr, "project").daily == [-300, 7700, -300, 9700]
    assert ledger(tr).metrics["stops"] == 1


def test_cost_models_close_today_and_fee_shock():
    tr = replay("DCE.m", "AD", rows(1), [1])
    assert ledger(tr, "project").metrics["net"] == 9500
    assert ledger(tr, "base").metrics["net"] == 9400
    assert ledger(tr, "double").metrics["net"] == 9000
    assert ledger(tr, "stress").metrics["net"] == 8800
    assert components("DCE.i", tr.steps[0], "stress") == (400, 400, 400, 400)
    assert sum(ledger(tr).daily) == sum(a["net"] for a in ledger(tr).deals)


def test_delayed_price_and_direction_index():
    panel = rows(4)
    panel["2026-01-02"]["moves"]["AD"][3] = label(-3333, early=1)
    tr = replay("DCE.m", "AD", panel, [0, -1, 0, 0], 5)
    assert ledger(tr).metrics["gross"] == -3333
    assert ledger(tr).metrics["short_net"] == -3933
    assert ledger(replay("DCE.m", "AD", panel, [0, -1, 0, 0], 3)).metrics["gross"] == 10000
    with pytest.raises(ValueError, match="PROPOSALS"):
        replay("DCE.m", "AD", panel, [0, -1, 0, 0], 4)


def test_missing_exit_is_not_a_saved_loss():
    panel = rows(4)
    panel["2026-01-03"]["from_prior"]["SW"][0] = "unresolved"
    tr = replay("DCE.m", "SW", panel, [1] * 4)
    assert tr.invalid and len(tr.steps) == 1
    assert not ledger(tr).metrics["valid"] and ledger(tr).metrics["net"] is None
    panel["2026-01-03"]["from_prior"]["SW"][0] = "unfilled"
    assert replay("DCE.m", "SW", panel, [1] * 4).invalid
    assert not replay("DCE.m", "SW", panel, [0, 1, 1, 1]).invalid
    panel["2026-01-03"]["from_prior"]["contract"] = "DCE.m2701"
    assert replay("DCE.m", "ON", panel, [0, 1, 0, 0]).invalid


def test_broken_daily_chain_stops():
    panel = rows(3)
    panel["2026-01-02"]["from_prior"]["days_hash"] = "wrong"
    tr = replay("DCE.m", "SW", panel, [1, 1, 1])
    assert tr.invalid.endswith("broken_link")


def test_drawdown_from_zero():
    assert drawdown([-10, 8, -15, 40, -3]) == 17
    assert drawdown([]) == 0


def test_signals_are_detached_from_execution():
    a = {k: 0.2 for k in "week d3 d5 d20 mid d1 d60 body oi vol channel rel".split()}
    x = {k: 0.05 for k in "m1 m5 m15 gap run since upper lower location vw close15 accel".split()}
    x.update(up5=3, down5=0, m15=0.4, close15=0.7, upper=0.2)
    snap = Snapshot(a, {k: x for k in ("open", "hour", "pm", "night", "late")}, 1.7)
    assert propose(BOOK["opening"], snap) == 1
    assert propose(BOOK["opening"], snap._replace(bars={"open": {**x, "m1": 0.3}})) == 0
    assert len(BOOK) == len(CANDIDATES)
    for candidate in CANDIDATES:
        assert propose(candidate, snap) in (-1, 0, 1)
        assert propose(candidate, snap._replace(bars={})) == 0
        assert propose(candidate, snap._replace(higher={})) == 0
    with pytest.raises(ValueError, match="UNKNOWN_RULE"):
        propose(replace(BOOK["opening"], code="unmapped"), snap)
    assert all(c.key != "night" for c in choices("DCE.lh"))
    assert not (set(choices("DCE.lh")) == set(choices("SHFE.cu")))


def test_contemporaneous_median_no_future_or_pnl():
    panel = {
        p: {d: {"higher": {"d20": k if d == "a" else 100}, "x": {}, "moves": {"ignored": 99999}} for d in ("a", "b")}
        for k, p in enumerate(PRODUCTS)
    }
    a = snapshots(panel)
    assert a["DCE.lh"]["a"].relative == -4.5
    for data in panel.values():
        data["b"]["higher"]["d20"] = -400
        data["a"]["moves"] = {"unknown": 100}
    b = snapshots(panel)
    assert a["DCE.lh"]["a"] == b["DCE.lh"]["a"]
