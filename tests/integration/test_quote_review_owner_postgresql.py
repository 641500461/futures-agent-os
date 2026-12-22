"""Synthetic full reviews cannot override a broken path at owner submission."""

from dataclasses import replace
from datetime import datetime, UTC, timedelta
from decimal import Decimal
import os

import pytest
from sqlalchemy import text

from futures_agent_os.adapters.quote_review_path import QuoteReviewPath
from futures_agent_os.decision import TradeDirection
from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
from arch004_market_fixture import _market
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from test_arch_004_plan_owner_postgresql import setup, simulation_db, _approve  # noqa:F401

pytestmark = pytest.mark.skipif(
    "fao_arch007_shadow_" not in os.getenv("FAO_DATABASE_URL", ""), reason="requires disposable ARCH-007 PostgreSQL"
)


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("stop", "DEFER:STOP_BEFORE_ENTRY"),
        ("target", "DEFER:TARGET_BEFORE_ENTRY"),
        ("restart", "DEFER:QUOTE_REVIEW_PATH_UNAVAILABLE"),
        ("spread", "DEFER:QUOTE_REVIEW_SPREAD_OUT_OF_RANGE"),
        ("fee", "DEFER:QUOTE_REVIEW_ECONOMICS_CHANGED"),
        ("quantity", "DEFER:QUOTE_REVIEW_ONE_LOT_REQUIRED"),
        ("valid", None),
        ("pending", None),
        ("flat_again", None),
    ],
)
def test_exact_current_owner_quote_and_submission_are_bound(request, case, reason):
    db, runtime, initial, current, sim = request.getfixturevalue("setup")
    anchor = current[0].market
    p = initial.plan
    protection = replace(
        p.protection, take_profit_price=Decimal(6020), source_ref="q4:" + anchor.expected_content_sha256
    )
    plan = replace(p, protection=protection, quantity=Decimal(2 if case == "quantity" else 1))
    intent = _approve(db, replace(initial, plan=plan, critic_plan_hash=plan.plan_hash))
    path = QuoteReviewPath()
    runtime.quote_path = path
    name = plan.instrument
    path.start(name, plan.created_at.value, anchor, ())
    bid = {"stop": "5989", "target": "6021"}.get(case, "5999")
    # SQL rejects future-dated admissions. Fit both observations between
    # the committed source and the actual wall clock after review.
    delta = datetime.now(UTC) - anchor.as_of.value

    def stamp(n):
        return RecordedAt.from_datetime(anchor.as_of.value + delta * n / 4)

    middle = _market(stamp(1), stamp(2), bid=bid, ask=str(int(bid) + 2), same_rule_as=anchor)
    path.observe(name, middle)
    entry = _market(
        stamp(3),
        stamp(4),
        bid="5996" if case == "spread" else "5999",
        ask="6001",
        same_rule_as=anchor,
        close_today_fee="7" if case == "fee" else None,
    )
    current[0] = replace(current[0], market=entry)
    path.observe(name, entry)
    if case == "restart":
        runtime.quote_path = QuoteReviewPath()
    result = runtime.submit("reviewed", intent, now=entry.as_of)
    if reason:
        assert result["outcome"] == "DEFER" and result["reason"] == reason, result["reason"]
        assert result["order_id"] is None
        with db.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM fao.grok_simulation_order")) == 0
            for table in ("risk_budget_reservation", "autonomy_gate_receipt"):
                assert (
                    c.scalar(
                        text("SELECT count(*) FROM fao." + table + " WHERE plan_id=:p"), dict(p=plan.plan_id.value)
                    )
                    == 0
                )
            assert not sim.state(c).positions
    else:
        assert result["outcome"] == "RESOLVED", result["reason"]
        assert result["order_id"] is not None
    if case in ("pending", "flat_again"):
        if case == "flat_again":
            # The original lot is gone. A restart must not reset the trading-day limit.
            opening = _market(stamp(5), stamp(6), same_rule_as=anchor)
            closing = _market(stamp(7), stamp(8), bid="6021", ask="6023", same_rule_as=anchor)
            assert len(runtime.market_event(opening, now=opening.as_of)) == 1
            assert len(runtime.market_event(closing, now=closing.as_of)) == 1
            with db.connect() as c:
                assert sim.state(c).positions == () and sim.state(c).conservation_residual == 0
            # A fresh proposal after the exit has a new path and valid book.
            entry = _market(stamp(9), stamp(10), same_rule_as=anchor)
            current[0] = replace(current[0], market=entry)
        runtime.quote_path = QuoteReviewPath()
        runtime.quote_path.start(name, plan.created_at.value, anchor, [entry])
        next_plan = replace(plan, plan_id=EntityId.new("trade_plan"))
        other = _approve(db, replace(intent, plan=next_plan, critic_plan_hash=next_plan.plan_hash))
        blocked = runtime.submit("second", other, now=entry.as_of)
        assert blocked["outcome"] == "DEFER" and blocked["reason"] == "DEFER:QUOTE_REVIEW_DAILY_OPEN_LIMIT"
        assert blocked["order_id"] is None
        with db.connect() as c:
            assert (
                c.scalar(
                    text("SELECT count(*) FROM fao.grok_simulation_order WHERE source_ref='local-simulation:grok-002'")
                )
                == 1
            )
    runtime.quote_path = QuoteReviewPath()
    again = runtime.submit("reviewed", intent, now=entry.as_of)
    assert (again["outcome"], again["order_id"]) == (result["outcome"], result["order_id"])


@pytest.mark.parametrize("short", [False, True])
@pytest.mark.parametrize("case", ["stop", "target", "spread", "liquidity", "expired", "valid"])
def test_after_submission_first_executable_book_cannot_revive_the_entry(request, short, case):
    db, runtime, initial, current, sim = request.getfixturevalue("setup")
    anchor = current[0].market
    stop, target = (6005, 5995) if short else (5995, 6005)
    p = initial.plan
    protection = replace(
        p.protection,
        stop_price=Decimal(stop),
        take_profit_price=Decimal(target),
        source_ref="q4:" + anchor.expected_content_sha256,
    )
    plan = replace(
        p, protection=protection, quantity=Decimal(1), direction=TradeDirection.SHORT if short else TradeDirection.LONG
    )
    thesis = ThesisInvalidationSpec("ask" if short else "bid", "GTE" if short else "LTE", Decimal(stop), 1)
    intent = _approve(db, replace(initial, plan=plan, critic_plan_hash=plan.plan_hash, thesis_predicate=thesis))
    path = QuoteReviewPath()
    runtime.quote_path = path
    path.start(plan.instrument, plan.created_at.value, anchor, ())
    cutoff = datetime.now(UTC)
    approved_book = _market(
        RecordedAt.from_datetime(anchor.as_of.value + (cutoff - anchor.as_of.value) / 2),
        RecordedAt.from_datetime(cutoff),
        same_rule_as=anchor,
    )
    path.observe(plan.instrument, approved_book)
    current[0] = replace(current[0], market=approved_book)
    submitted = runtime.submit("entry", intent, now=approved_book.as_of)
    assert submitted["outcome"] == "RESOLVED", submitted["reason"]
    # Restart without the in-memory path. The accepted order must retain its
    # owner-side restrictions, including when the entry side is still in band.
    runtime.quote_path = None

    def later(sec):
        return RecordedAt.from_datetime(cutoff + timedelta(seconds=sec))

    at = 31 if case == "expired" else 1
    bid, ask = {
        "stop": (6003, 6005) if short else (5995, 5997),
        "target": (5993, 5995) if short else (6005, 6007),
        "spread": (6000, 6003) if short else (5997, 6000),
    }.get(case, (5999, 6001))
    observation = _market(
        later(at),
        later(at + 0.5),
        bid=str(bid),
        ask=str(ask),
        bid_size="0.5" if case == "liquidity" and not short else "1",
        ask_size="0.5" if case == "liquidity" and short else "1",
        same_rule_as=anchor,
    )
    fills = runtime.market_event(observation, now=observation.as_of)
    assert len(fills) == int(case == "valid")
    assert not runtime.market_event(observation, now=observation.as_of)
    next_book = _market(later(at + 1), later(at + 2), same_rule_as=anchor)
    assert not runtime.market_event(next_book, now=next_book.as_of)
    with db.connect() as c:
        order = (
            c.execute(text("SELECT * FROM fao.grok_simulation_order WHERE order_id=:id"), {"id": submitted["order_id"]})
            .mappings()
            .one()
        )
        assert order["status"] == ("FILLED" if case == "valid" else "CANCELLED")
        if case != "valid":
            assert order["cancel_reason"] == "QUOTE_REVIEW_" + case.upper()
        assert bool(sim.state(c).positions) == (case == "valid")
        assert sim.state(c).conservation_residual == 0
