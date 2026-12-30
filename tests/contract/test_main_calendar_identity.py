"""Source calendar -> RAM ingress -> durable dedup contracts; no SDK/model/DB.

Market containers stub execution qualification (covered separately); calendar
attribution and durable idempotency below use the real domain implementations.
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
import hashlib
import json

import pytest

from test_tqsdk_session_status import fact
from futures_agent_os.adapters.main_market_ingress import MainMarketIngress
from futures_agent_os.adapters.tqsdk_session_status import observed_open_calendar, TqTradingDays
from futures_agent_os.agent_orchestration.v3_durable import (
    AutonomyWorkflowOrchestrator,
    InMemoryAutonomyWorkflowRepository,
    StageDisposition,
    StageResult,
    TriggerOrigin,
    WorkflowRunStatus,
)
from futures_agent_os.reference_market_data import Exchange, TradingDateService, Variety
from futures_agent_os.shared_kernel import RecordedAt, ShanghaiTimestamp

VARIETY = Variety(Exchange.DCE, "I", "iron ore")


def market(quote, days=None):
    calendar = observed_open_calendar(quote, VARIETY, trading_days=days)
    resolution = TradingDateService(calendar).resolve(
        VARIETY, ShanghaiTimestamp.from_iso(quote.source_time.isoformat()), RecordedAt.from_datetime(quote.acquired_at)
    )
    return SimpleNamespace(
        as_of=RecordedAt.from_datetime(quote.acquired_at),
        rule_resolution=SimpleNamespace(rule=SimpleNamespace(instrument=SimpleNamespace(reference_id="DCE.I2701"))),
        trading_date_resolution=resolution,
        eligible_for=lambda purpose: None,
    )


def fresh(seconds=0, **changes):
    base = fact("2026-11-12T21:38:00+08:00", night=(("21:00:00", "23:00:00"),))
    return replace(
        base,
        source_time=base.source_time + timedelta(seconds=seconds),
        acquired_at=base.acquired_at + timedelta(seconds=seconds),
        last_price=Decimal(800 + seconds),
        **changes,
    )


def days():
    return TqTradingDays(
        ((date(2026, 11, 12), True), (date(2026, 11, 13), True)), fresh().acquired_at - timedelta(hours=1)
    )


def ingress():
    return MainMarketIngress(account_id="account", decision_scope="scope", instruments=("DCE.I2701",))


def test_same_slot_fresh_quotes_have_one_stable_calendar_event_and_durable_run():
    owner = ingress()
    repository = InMemoryAutonomyWorkflowRepository()
    keys = []
    run_ids = []
    payloads = []
    for second in range(0, 60, 5):
        quote = fresh(second)
        owner.publish(market(quote, days()))
        event = owner.events("DCE.I2701", quote.acquired_at)[0]
        keys.append(event.key)
        payloads.append(event.payload())
        run_ids.append(repository.create(TriggerOrigin.SCHEDULE, event.key, event.payload()).run_id)
    assert len(set(keys)) == len(set(run_ids)) == len(repository.runs) == 1
    assert all(payload == payloads[0] for payload in payloads)


def test_expired_slot_is_not_repeatedly_dispatched_on_fresh_heartbeats():
    class Expired:
        calls = 0

        def execute(self, command):
            self.calls += 1
            return StageResult(StageDisposition.DEFER, reason="EXPIRED_OR_NO_SOURCE")

    owner = ingress()
    repository = InMemoryAutonomyWorkflowRepository()
    expired = Expired()
    workflow = AutonomyWorkflowOrchestrator(repository, expired)
    for second in range(0, 60, 5):
        quote = fresh(second)
        owner.publish(market(quote, days()))
        event = owner.events("DCE.I2701", quote.acquired_at)[0]
        run = workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
        assert workflow.run(run.run_id, "fixture", now=quote.acquired_at).status is WorkflowRunStatus.DEFERRED
    assert expired.calls == 1
    assert len(repository.runs) == 1


def test_actual_quote_acquisition_and_source_link_are_preserved_without_claiming_calendar_publish_time():
    first, second = fresh(), fresh(5)
    left, right = (
        observed_open_calendar(q, VARIETY, trading_days=days()).schedules[0].provenance for q in (first, second)
    )
    assert left.source_ref == right.source_ref
    assert left.acquired_at.value == first.acquired_at
    assert right.acquired_at.value == second.acquired_at
    assert left.source_published_at is right.source_published_at is None
    assert left.source_revision != right.source_revision
    for quote, provenance in ((first, left), (second, right)):
        exact = hashlib.sha256(json.dumps(quote.to_dict(), sort_keys=True).encode()).hexdigest()
        assert exact in provenance.source_revision


@pytest.mark.parametrize("change", ["period", "source", "dated_rows"])
def test_real_period_or_source_calendar_change_has_distinct_event_identity(change):
    first = fresh()
    second = fresh(5)
    initial_days = days()
    later_days = initial_days
    if change == "period":
        second = replace(second, trading_time={**second.trading_time, "night": (("21:00:00", "23:30:00"),)})
    elif change == "source":
        later_days = replace(initial_days, source_ref="fixture:new-calendar-source")
    else:
        later_days = replace(initial_days, rows=initial_days.rows + ((date(2026, 11, 14), False),))
    keys = []
    for quote, calendar in ((first, initial_days), (second, later_days)):
        owner = ingress()
        owner.publish(market(quote, calendar))
        keys.append(owner.events("DCE.I2701", quote.acquired_at)[0].key)
    assert keys[0] != keys[1]


def test_calendar_fetch_time_alone_is_not_a_new_source_release():
    first = fresh()
    second = fresh(5)
    later_days = replace(days(), acquired_at=days().acquired_at + timedelta(seconds=5))
    keys = []
    for quote, calendar in ((first, days()), (second, later_days)):
        owner = ingress()
        owner.publish(market(quote, calendar))
        keys.append(owner.events("DCE.I2701", quote.acquired_at)[0].key)
    assert keys[0] == keys[1]


def test_new_slot_phase_and_trading_date_remain_distinct():
    events = []
    for clock in (
        "2026-11-12T09:05:00+08:00",
        "2026-11-12T09:15:00+08:00",
        "2026-11-12T10:35:00+08:00",
        "2026-11-13T09:05:00+08:00",
    ):
        quote = fact(clock)
        owner = ingress()
        owner.publish(market(quote))
        events.append(owner.events("DCE.I2701", quote.acquired_at)[0])
    assert len({event.key for event in events}) == 4


def test_stale_source_still_emits_no_event():
    quote = fresh()
    owner = ingress()
    owner.publish(market(quote, days()))
    assert owner.events("DCE.I2701", quote.acquired_at + timedelta(seconds=31)) == ()


def test_cross_midnight_same_observed_phase_preserves_calendar_identity():
    calendar_days = TqTradingDays(
        ((date(2026, 11, 12), True), (date(2026, 11, 13), True)), fresh().acquired_at - timedelta(hours=1)
    )
    events = []
    for clock in ("2026-11-12T23:59:55+08:00", "2026-11-13T00:00:05+08:00"):
        quote = fact(clock, night=(("21:00:00", "26:30:00"),))
        owner = ingress()
        owner.publish(market(quote, calendar_days))
        events.append(owner.events("DCE.I2701", quote.acquired_at)[0])
    assert events[0].calendar_sha256 == events[1].calendar_sha256
    assert events[0].phase_start == events[1].phase_start
    assert events[0].trading_date == events[1].trading_date == "2026-11-13"
    assert events[0].key != events[1].key  # A genuinely different 10-minute slot.
