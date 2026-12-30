"""Real deterministic SQL owner and selected evidence share commit/rollback."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_grok_002_simulation_postgresql import db, _market, at  # noqa: E402,F401
import test_market_snapshot_contracts as fixtures  # noqa: E402
from futures_agent_os.adapters.live_pilot_simulation import LivePilotSimulation
from futures_agent_os.reference_market_data import Exchange, Instrument, Variety
from futures_agent_os.reference_market_data.event_quote_retention import QuoteSample, RollingQuoteBuffer
from futures_agent_os.shared_kernel import RecordedAt
from futures_agent_os.reference_market_data.trading_calendar import trading_calendar_content_sha256


@pytest.mark.parametrize("variety", ("I", "LH", "M"))
def test_live_bridge_uses_later_quote_and_rolls_back_evidence_with_fill(db, monkeypatch, variety):  # noqa: F811
    target = Instrument(Variety(Exchange.DCE, variety, "synthetic owner integration"), "2606")
    base = fixtures.initial_acceptance_trading_calendar()
    schedules = tuple(replace(s, variety=target.variety) for s in base.schedules if s.variety.exchange is Exchange.DCE)
    calendar = replace(
        base,
        schedules=schedules,
        closures=(),
        reference_events=(),
        expected_content_sha256=trading_calendar_content_sha256(schedules, (), ()),
    )
    monkeypatch.setattr(fixtures, "instrument", lambda: target)
    monkeypatch.setattr(fixtures, "initial_acceptance_trading_calendar", lambda: calendar)
    first = _market(at(13), at(14), reviewed_gap=False)
    second = _market(
        RecordedAt.from_datetime(at(14).value + timedelta(seconds=1)),
        RecordedAt.from_datetime(at(14).value + timedelta(seconds=2)),
        same_rule_as=first,
        reviewed_gap=False,
    )
    buffer = RollingQuoteBuffer(started_at=first.as_of.value - timedelta(minutes=1))
    for snapshot in (first, second):
        buffer.observe(
            QuoteSample(
                target.reference_id,
                snapshot.as_of.value,
                snapshot.as_of.value,
                {"fixture": "SYNTHETIC_OWNER_INTEGRATION"},
                "test",
            )
        )
    bridge = LivePilotSimulation(instruments=(target.reference_id,))
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        bridge.initialize(c, first.as_of)
        c.execute(text("DELETE FROM fao.maint003_event_evidence"))
        event = bridge.process(c, first, buffer)
        assert event["outcome"] == "SIMULATED_ORDER_ACCEPTED"
        assert not bridge.owner.state(c).positions
    with pytest.raises(RuntimeError, match="rollback"):
        with db.begin() as c:
            c.execute(text("SET LOCAL ROLE fao_business_owner"))
            filled = bridge.process(c, second, buffer, assess=False)
            assert filled["outcome"] == "SIMULATED_FILL"
            assert bridge.owner.state(c).positions
            raise RuntimeError("rollback")
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert not bridge.owner.state(c).positions
        assert c.execute(text("SELECT count(*) FROM fao.maint003_event_evidence")).scalar_one() == 1
        event = LivePilotSimulation(instruments=(target.reference_id,)).process(c, second, buffer, assess=False)
        assert event["outcome"] == "SIMULATED_FILL"
        assert event["fills"][0]["price"] == "6001.0"
        assert bridge.owner.state(c).positions
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert LivePilotSimulation(instruments=(target.reference_id,)).process(c, second, buffer, assess=False) == event
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 1

    third = _market(
        RecordedAt.from_datetime(second.as_of.value + timedelta(seconds=1)),
        RecordedAt.from_datetime(second.as_of.value + timedelta(seconds=2)),
        bid="5998.0",
        ask="6000.0",
        same_rule_as=first,
        reviewed_gap=False,
    )
    buffer.observe(
        QuoteSample(
            target.reference_id,
            third.as_of.value,
            third.as_of.value,
            {"fixture": "SYNTHETIC_OWNER_INTEGRATION_EXIT"},
            "test",
        )
    )
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        closed = LivePilotSimulation(instruments=(target.reference_id,)).process(c, third, buffer, assess=False)
        assert closed["outcome"] == "SIMULATED_FILL"
        assert len(closed["closed_reviews"]) == 1
        assert any("费用2" in finding for finding in closed["closed_reviews"][0]["findings"])
        assert closed["snapshot"]["snapshot_id"] == str(third.snapshot_id)
        assert len(closed["fills"]) == 1
        assert not bridge.owner.state(c).positions
        assert bridge.owner.state(c).conservation_residual == 0
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 2


def test_selected_dynamic_quote_is_consumed_before_owner_admission(db, monkeypatch):  # noqa: F811
    from test_grok_006_daily_limits_postgresql import _dynamic_market

    target = Instrument(Variety(Exchange.DCE, "I", "synthetic dynamic owner integration"), "2606")
    base = fixtures.initial_acceptance_trading_calendar()
    schedules = tuple(replace(s, variety=target.variety) for s in base.schedules if s.variety.exchange is Exchange.DCE)
    calendar = replace(
        base,
        schedules=schedules,
        closures=(),
        reference_events=(),
        expected_content_sha256=trading_calendar_content_sha256(schedules, (), ()),
    )
    monkeypatch.setattr(fixtures, "instrument", lambda: target)
    monkeypatch.setattr(fixtures, "initial_acceptance_trading_calendar", lambda: calendar)
    market = _dynamic_market(0, reviewed_gap=False)
    buffer = RollingQuoteBuffer(started_at=market.as_of.value - timedelta(minutes=1))
    buffer.observe(
        QuoteSample(
            target.reference_id,
            market.as_of.value,
            market.as_of.value,
            {"fixture": "SYNTHETIC_DYNAMIC_ADMISSION"},
            "test",
        )
    )
    pilot = LivePilotSimulation(instruments=(target.reference_id,))
    called = []

    def verify_daily_fact(c, **kwargs):
        called.append(True)
        row = c.execute(text("SELECT fact_sha256 FROM fao.grok_daily_price_limit")).scalar_one()
        assert row == market.dynamic_price_limit_context.fact.content_sha256
        raise ValueError("injected owner refusal after daily fact verification")

    monkeypatch.setattr(pilot.owner, "accept_proposal", verify_daily_fact)
    with db.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        pilot.initialize(c, market.as_of)
        c.execute(text("DELETE FROM fao.maint003_event_evidence"))
        event = pilot.process(c, market, buffer)
        assert called == [True]
        assert event["outcome"] == "OWNER_REJECTED"
        assert "injected owner refusal" in event["reason"]
        # The admission savepoint also rolls back the provisional daily fact.
        assert c.execute(text("SELECT count(*) FROM fao.grok_daily_price_limit")).scalar_one() == 0
        assert not pilot.owner.state(c).positions
