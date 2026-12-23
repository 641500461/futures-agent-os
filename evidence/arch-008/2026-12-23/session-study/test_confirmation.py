"""The joint diagnostic gets at most one attempt per exchange day and one live position."""

from session_source import prior
from session_confirmation import Offer, choice, book_for, agreement
from session_reconcile import account
from test_learning import create, P, D, S


def proposal(p=P, vote=1, slot=0, positive=True, side=1, day=D):
    item = create(day)[3][0]
    return Offer(p, S, slot, side, vote, positive, item)


def test_disagreement_or_unavailable_is_not_a_direction():
    assert agreement([None, 1]) is None
    assert agreement([0, 0]) is None
    assert agreement([-1, 1]) is None
    assert agreement([1, 0]) == (1, 1) and agreement([-1, -1]) == (-1, 2)


def test_first_attempt_prioritises_clock_then_support_and_admitted_cost():
    morning = proposal(positive=False)
    later = proposal(p="DCE.pp", slot=1, vote=2)
    best = proposal(p="DCE.m", vote=2)
    options = [later, morning, best]
    assert choice(options, False, False, prior.START)[0] is best
    best.item[2][0] = 100001
    assert choice(options, False, False, prior.START)[0] is morning
    assert choice(options, True, False, prior.START)[0] is later
    assert choice(options, True, True, prior.START)[0] is best
    latest = proposal(p="DCE.i")
    latest.item[2][0] = 8000
    assert choice([latest, morning], False, False, prior.START)[0] is latest


def test_failed_morning_quote_cannot_chase_the_later_signal():
    morning = proposal()
    morning.item[2][3][0] = "band"
    later = proposal(slot=1)
    result = book_for([[morning, later]], [D], False, False, "base")
    assert not result.orders and result.stages["band"] == 1
    after = book_for([[later]], [D], False, False, "base")
    assert account(None, "base", after)["executions"] == 1


def test_confirmed_passes_only_same_sign():
    morning = proposal(positive=False)
    result = book_for([[morning]], [D], True, False, "base")
    assert not result.orders
    assert result.stages["idle"] == 1


def test_joint_position_remains_busy_on_rolled_exit_and_cannot_enter_twice():
    first = proposal()
    path = first.item[2][3][0]
    path[1] += 1440
    path[2] = "roll"
    path[-2][:] = [6000, -1000]
    days = [D, "2023-01-04", "2023-01-05"]
    second = proposal(day=days[1])
    third = proposal(day=days[2])
    book = book_for([[first], [second], [third]], days, False, False, "base")
    assert book.stages == {"occupied": 1, "trades": 2}
    assert book.net == [4880, -2120, 2760]
    assert account(None, "base", book)["executions"] == 2
    assert [r.begin for r in book.orders] == [0, 2]


def test_opposite_side_tie_break_and_skip_are_independent_of_path():
    morning = proposal()
    corn = proposal(p="DCE.c")
    later = proposal(p="DCE.y", slot=1)
    earlier = proposal(p="CZCE.CF")
    for options in ((corn, later, earlier), (later, earlier, corn)):
        assert choice(options, False, False, prior.START)[0] is earlier
    morning.item[2][1] = prior.START + 1
    morning.item[2][3] = None
    assert choice([morning], False, False, prior.START) == (None, "capital")
    assert choice([morning], False, True, prior.START)[0] is morning
    assert choice([morning, later], False, False, prior.START)[0] is later
