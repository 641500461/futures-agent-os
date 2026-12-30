"""Tests with small, deterministic, pre-close inputs. No provider access."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

import comp_rules as s
from comp_paths import decision, late_terms, trajectory, market
from comp_contribution import curve, unchanged
from comp_book import MODES, included, Agenda, new_panel, prepare, operate
from comp_windows import window, summarize, PREVIOUS, SHOCKS, SHARE
from comp_reference import same, replay
from spread_signals import observed

Market = observed.__globals__["Market"]


def features(**updates):
    return dict(
        dict(
            week=1, trend=1, quiet=True, residual=1, reversal=0, escape=0, first=1, beyond=0, jump=0, change=1, last=1
        ),
        **updates,
    )


@pytest.mark.parametrize(
    "p,inputs,expected",
    [
        (s.CF, dict(reversal=-1), {"FR": -1}),
        (s.CF, dict(escape=1), {"FB": 1, "FN": 1}),
        (s.CF, dict(escape=1, trend=-1), {}),
        (s.CF, dict(escape=1, quiet=False), {}),
        (s.CF, dict(beyond=1, first=-1), {"FT": 1, "FP": 1}),
        (s.Y, dict(change=-1, last=-1, jump=1), {"YR": -1}),
        (s.Y, dict(change=-1, last=1, jump=1), {}),
        (s.Y, dict(beyond=1), {"YB": 1, "YN": 1}),
        (s.Y, dict(beyond=1, residual=-1), {}),
        (s.Y, dict(reversal=-1, week=-1), {"YT2": -1, "YP": -1}),
        (s.Y, dict(reversal=-1), {}),
        (s.CF, dict(week=0, trend=0), {}),
    ],
)
def test_completed_lunch_signals(p, inputs, expected):
    assert s.afternoon(p, features(**inputs)) == expected


def test_limits_and_scope():
    assert s.admissible("FB", 150000) and not s.admissible("FB", 150001)
    assert s.admissible("YN", 250000) and not s.admissible("YN", 250001)
    for n, v in s.SPECS.items():
        if v["scope"] not in ("pool", s.PP):
            assert MODES[n] == v["scope"] + ".one"
        if v["scope"] == "pool":
            assert included(SimpleNamespace(p=s.HOG, k="HS"), v)
            assert not included(SimpleNamespace(p=s.HOG, k="another"), v)
            assert sum(included(SimpleNamespace(p=s.CU, k=exit_kind), v) for exit_kind in s.EXITS) == 1


@pytest.mark.parametrize(
    "kind,u,fee,delta,closes,quarter,keep",
    [
        ("CA", 100, 15, 0, [100], False, True),
        ("CA", 99, 15, 10, [99], False, False),
        ("CH", 50, 50, 0, [50], False, True),
        ("CH", 50, 51, 0, [50], False, False),
        ("CS", 86, 20, 14, [86], False, True),
        ("CS", 20, 21, 100, [20], False, False),
        ("CS", 110, 20, -11, [110], False, False),
        ("CM", 80, 20, 0, [110, 110, 80], False, True),
        ("CM", 100, 20, 0, [100, 100], False, False),
        ("CM", 105, 20, 0, [105], True, True),
        ("CM", 19, 20, 0, [180, 180, 19], False, False),
        ("CM", None, 20, 0, [], True, False),
    ],
)
def test_overnight_boundaries(kind, u, fee, delta, closes, quarter, keep):
    assert (not decision(kind, u, 100, fee, delta, closes, quarter)) == keep


def candle(day, minute, op, close=None):
    if close is None:
        close = op
    return (market.minute(day, minute), 0, op, max(op, close), min(op, close), close, 40, 50)


def test_cost_grid_and_lunch_clock():
    day = s.DAYS[84]
    op = 1_550_000
    am = tuple(candle(day, i, op) for i in (540, 555, 570, 585))
    after = tuple(candle(day, i, op, op + 500) for i in (600, 630, 645, 660, 675))
    a = Market(s.CF, "CZCE.CF109", 500, (op,) * 61, 14 * 20100, am, 44, 5)
    k, fee = late_terms(a, after, 1, 0)
    assert k.refs == (op + 500,) and k.distance == 5500 and k.risk == fee + 27500
    assert fee == 11720
    k2, _ = late_terms(a, after, -1, 4)
    assert k2.distance == 8500 and k2.refs == k.refs
    assert late_terms(replace(a, tr14=14 * 10), after, -1, 0)[0].distance == 2000
    with pytest.raises(ValueError):
        late_terms(a, after[:4], 1, 0)


def synthetic(side=1):
    days = s.DAYS[80:82]
    op = 7_000_000
    sym = "SHFE.cu2106"
    x = SimpleNamespace(days=days, primary=lambda j, p: sym, final=set())
    k = SimpleNamespace(products=(s.CU,), symbols=(sym,), dirs=(side,), refs=(op,), bands=(100000,), distance=10000)
    values = {}
    for j, rows in enumerate(
        (
            ((630, 0), (640, 2000), (855, 12000), (860, 12000), (865, 12000), (870, 12000), (885, 5000), (890, 4000)),
            ((540, 20000),),
        )
    ):
        values[j, s.CU, sym] = {m: candle(days[j], m, op + side * d) for m, d in rows}
    return x, k, values


@pytest.mark.parametrize("side", [1, -1])
def test_delayed_fill_does_not_shift_scheduled_reference(side):
    x, k, tape = synthetic(side)

    def run(kind):
        return trajectory(x, tape, 0, k, kind, 1, 640, friction=6000, trace=True)

    # The first day actually earned 1R at 14:30. Move only the delayed open one tick.
    assert run("CA")["through"] == x.days[1]
    d = tape[0, s.CU, k.symbols[0]]
    d[640] = candle(x.days[0], 640, k.refs[0] + side * 3000)
    assert run("CA")["end"] == market.minute(x.days[0], 885)
    assert run("CS")["through"] == x.days[1]
    assert run("CS")["checks"][0][3] == 15000
    del d[630]
    assert run("CS")["end"] == market.minute(x.days[0], 885)
    assert run("day")["reason"] == "day"
    assert run("day")["through"] == x.days[0]
    d[855] = candle(x.days[0], 855, k.refs[0] - side * 15000)
    assert run("CH")["reason"] == "stop" and run("CH")["gap"] == 1


def test_drawdown_from_open_and_decline_after_profit():
    v = curve(("a", "b", "c", "d", "e"), [400, -120, 30, -80, 700])
    assert (v["peak"], v["trough"], v["dd"]) == ("a", "d", 170)
    assert curve(("a", "b"), [-340, 120])["peak"] == "initial"
    values = [-1] * 253 + [0, 1]
    r = summarize(values, 0, values)
    assert r["negative"] == 253 and r["disjoint"] == 2 and r["runs"] == 1


@pytest.fixture(scope="module")
def control():
    return prepare(new_panel(s.prior.build()))


def test_core_replay(control):
    for y in s.STARTS:
        for c in (*s.BOTH, "combined"):
            a = operate(control, s.PRIMARY, c, y)
            choice = {yr: MODES[s.PRIMARY] for yr in s.YEARS if yr >= y}
            net, tickets, limits = replay(control.views[s.PRIMARY][0], choice, c)
            assert a.net == net[s.FIRST[y] :] and limits["peak_slots"] == 1
            same(tickets, a)
            removed = operate(control, s.PRIMARY, c, y, exclude=s.HOG)
            assert not unchanged(a, removed)["retained"]
            assert unchanged(a, a)["identical"]
            assert not any(t.signal.p == s.HOG for t in removed.orders)


def test_control_matches_prior_and_cutoff(control):
    values = s.read(PREVIOUS)[s.PRIMARY]
    shocks = s.read(SHOCKS)[s.PRIMARY]["values"]
    for i in (0, 73, 430, 703, 1194):
        z, a, b, _ = window(control, s.PRIMARY, i)
        assert a == values["base"]["paths"][i] and b == values["stress"]["paths"][i]
        assert all(z[c] == shocks[c][i] for c in SHARE)


def test_slot_is_not_resold_on_decision_day(control):
    days = control.views[s.PRIMARY][0].agenda("pool")
    i = next(i for i, r in days.items() if len(r) > 1 and all(z.risk < 140000 for z in r))
    first, after = days[i][:2]
    later = replace(after, cut=810)
    agenda = Agenda(control, (later, first), False)
    assert agenda.agenda("pool")[i] == (first, later)
    from quality_book import schedule
    from collections import Counter

    plan = schedule(s.START, s.START, Counter(), "pp", "normal", [first, later], [], control.terms)
    assert [r[1] for r in plan] == ["attempt", "competing"]
