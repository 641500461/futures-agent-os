"""Live review may not revive a crossed entry on a later return to the band."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest

from futures_agent_os.adapters.quote_review_path import QuoteReviewPath
from futures_agent_os.adapters.main_market_ingress import MainMarketIngress
from futures_agent_os.shared_kernel import RecordedAt
from test_main_research_window import point, project
from test_market_snapshot_contracts import at

START = at(14).value
NAME = "SHFE.AG2606"


def book(t, bid=100, ask=101, size=1):
    asof = RecordedAt.from_datetime(START + timedelta(seconds=t))
    row = NS(
        bid_price=NS(amount=bid),
        ask_price=NS(amount=ask),
        bid_size=NS(amount=size),
        ask_size=NS(amount=1),
        event_time=asof,
        available_time=asof,
    )
    return NS(
        expected_content_sha256="t" + str(t),
        as_of=asof,
        active_observations=[row],
        rule_resolution=NS(
            rule=NS(tick_size=NS(amount=1), multiplier=NS(amount=10), fees=NS(open_fee="1", close_today_fee="2"))
        ),
    )


def plan(anchor="t0", short=False):
    return NS(
        plan=NS(
            instrument=NAME,
            direction=NS(value="SHORT" if short else "LONG"),
            created_at=RecordedAt.from_datetime(START),
            expires_at=RecordedAt.from_datetime(START + timedelta(seconds=300)),
            protection=NS(
                source_ref="q4:" + anchor,
                stop_price=Decimal(105 if short else 96),
                take_profit_price=Decimal(92 if short else 109),
            ),
        )
    )


@pytest.mark.parametrize("short", [True, False])
@pytest.mark.parametrize("barrier", ["STOP", "TARGET"])
def test_touch_and_return_after_review_stays_blocked(short, barrier):
    path = QuoteReviewPath()
    path.start(NAME, START, book(0), ())
    rising = (barrier == "STOP") == short
    path.observe(NAME, book(1, 109 if rising else 91, 110 if rising else 92))
    current = book(3)
    path.observe(NAME, current)
    with pytest.raises(ValueError, match=barrier + "_BEFORE_ENTRY"):
        path.validate(plan(short=short), current, current.as_of)


def test_no_history_reuse_on_restart_or_other_source_and_no_lookahead():
    path = QuoteReviewPath()
    current = book(1)
    with pytest.raises(ValueError, match="UNAVAILABLE"):
        path.validate(plan(), current, current.as_of)
    path.start(NAME, START, book(0), (current,))
    path.observe(NAME, book(2, 92, 93))
    path.validate(plan(), current, current.as_of)
    with pytest.raises(ValueError, match="UNAVAILABLE"):
        path.validate(plan("wrong"), current, current.as_of)
    with pytest.raises(ValueError, match="UNAVAILABLE"):
        path.validate(plan(), book(3), book(3).as_of)


def test_invalid_book_during_review_is_not_erased_by_a_later_valid_quote():
    path = QuoteReviewPath()
    path.start(NAME, START, book(0), ())
    first, current = book(1), book(3)
    for item in (first, book(2, size=0), current):
        path.observe(NAME, item)
    path.validate(plan(), first, first.as_of)
    with pytest.raises(ValueError, match="GAP"):
        path.validate(plan(), current, current.as_of)


@pytest.mark.parametrize("field", ["open_fee", "close_today_fee", "multiplier", "tick_size"])
def test_changed_economics_after_proposal_block_entry_without_changing_earlier_cuts(field):
    path = QuoteReviewPath()
    path.start(NAME, START, book(0), ())
    first, changed, current = book(1), book(2), book(3)
    rule = changed.rule_resolution.rule
    if field in ("open_fee", "close_today_fee"):
        setattr(rule.fees, field, "4")
    else:
        getattr(rule, field).amount = 4
    for item in (first, changed, current):
        path.observe(NAME, item)
    path.validate(plan(), first, first.as_of)
    for item in (changed, current):
        with pytest.raises(ValueError, match="ECONOMICS_CHANGED"):
            path.validate(plan(), item, item.as_of)


@pytest.mark.parametrize(
    "later,reason",
    [(book(31), "GAP"), (book(1, 99, 102), "SPREAD"), (book(1, 100, 101, 0), "LIQUIDITY"), (book(310), "UNAVAILABLE")],
)
def test_gap_spread_and_liquidity(later, reason):
    path = QuoteReviewPath()
    path.start(NAME, START, book(0), ())
    path.observe(NAME, later)
    with pytest.raises(ValueError, match=reason):
        path.validate(plan(), later, later.as_of)


def test_ingress_observes_before_any_exposure_and_idempotent_reprojection_does_not_reset():
    path = QuoteReviewPath()
    owner = MainMarketIngress(account_id="account", decision_scope="scope", instruments=(NAME,), quote_path=path)
    source = point()
    owner.publish(source)
    project(owner, source)
    later = point(0, 3)
    owner.publish(later)
    project(owner, source)
    intent = plan(source.expected_content_sha256)
    # This fixture has a bid above our synthetic long target.
    with pytest.raises(ValueError, match="TARGET_BEFORE_ENTRY"):
        path.validate(intent, later, later.as_of)
