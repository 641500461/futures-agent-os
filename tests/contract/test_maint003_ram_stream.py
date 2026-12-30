"""Persistent source-loop contracts; source updates never fabricate fills."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from futures_agent_os.adapters.tqsdk_ram_stream import stream_tq_research_quotes
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError
from futures_agent_os.adapters.tqsdk_use_admission import TqSourceUseGrant, TqUse
from futures_agent_os.shared_kernel import RecordedAt


def grant(uses=None):
    now = datetime.now(UTC)
    return TqSourceUseGrant(
        "tqsdk:quote:v1",
        frozenset(("DCE.I", "DCE.LH")),
        frozenset(uses or (TqUse.RESEARCH, TqUse.LOCAL_RAW_RETENTION)),
        "operator-reviewed-source",
        "a" * 64,
        RecordedAt.from_datetime(now - timedelta(days=1)),
        RecordedAt.from_datetime(now + timedelta(days=1)),
        False,
        "LOCAL_ONLY",
    )


class API:
    def __init__(self):
        self.at = datetime.now(UTC) - timedelta(seconds=3)
        self.ref = SimpleNamespace(
            datetime=self.source_time(),
            underlying_symbol="DCE.i2701",
            last_price=800,
            bid_price1=799,
            ask_price1=801,
            bid_volume1=5,
            ask_volume1=5,
            lower_limit=700,
            upper_limit=900,
            price_tick=1,
        )
        self.polls = 0
        self.closed = False

    def source_time(self):
        return self.at.astimezone(ZoneInfo("Asia/Shanghai")).isoformat()

    def get_quote(self, _symbol):
        return self.ref

    def wait_update(self, deadline):
        self.polls += 1
        if self.polls == 2:
            self.at += timedelta(seconds=1)
            self.ref.datetime = self.source_time()
        return True

    def close(self):
        self.closed = True


def test_stream_uses_one_session_deduplicates_and_closes():
    api = API()
    facts = []
    statuses = []
    count = stream_tq_research_quotes(
        ("KQ.m@DCE.i",),
        grants=(grant(),),
        on_quote=facts.append,
        on_status=lambda *args: statuses.append(args),
        should_stop=lambda: api.polls >= 3,
        account="test",
        password="test",
        api_factory=lambda *_: api,
    )
    assert count == len(facts) == 2
    assert statuses == [("KQ.m@DCE.i", "SOURCE_CURRENT")]
    assert api.closed


@pytest.mark.parametrize(
    "symbol,uses",
    [
        ("KQ.m@SHFE.ag", None),
        ("KQ.m@DCE.i", (TqUse.DISPLAY,)),
    ],
)
def test_scope_and_grant_fail_before_network(symbol, uses):
    def forbidden(*_):
        pytest.fail("network opened before grant preflight")

    with pytest.raises(TqQuoteError):
        stream_tq_research_quotes(
            (symbol,),
            grants=(grant(uses),),
            on_quote=lambda _: None,
            account="test",
            password="test",
            api_factory=forbidden,
        )


def test_stale_data_yields_status_without_usable_quote():
    api = API()
    api.at -= timedelta(hours=1)
    api.ref.datetime = api.source_time()
    statuses = []
    facts = []
    stream_tq_research_quotes(
        ("KQ.m@DCE.i",),
        grants=(grant(),),
        on_quote=facts.append,
        on_status=lambda *args: statuses.append(args),
        should_stop=lambda: api.polls >= 1,
        account="test",
        password="test",
        api_factory=lambda *_: api,
    )
    assert not facts
    assert "future-dated or stale" in statuses[0][1]
    assert api.closed


def test_consumer_failure_closes_source():
    api = API()

    def consumer(_):
        raise ValueError("private downstream details")

    with pytest.raises(TqQuoteError, match="source or consumer failed") as error:
        stream_tq_research_quotes(
            ("KQ.m@DCE.i",),
            grants=(grant(),),
            on_quote=consumer,
            account="test",
            password="test",
            api_factory=lambda *_: api,
        )
    assert "private" not in str(error.value)
    assert api.closed


def test_research_decisions_only_transitions_restart_and_grant_link(tmp_path):
    from dataclasses import replace
    from futures_agent_os.adapters.ram_research_pilot import RamResearchPilot
    from futures_agent_os.adapters.tqsdk_quotes import normalize_tq_quote, _quote_payload
    from futures_agent_os.reference_market_data.event_quote_retention import EventQuoteJournal

    api = API()
    at = datetime.now(UTC)
    fact = normalize_tq_quote("KQ.m@DCE.i", _quote_payload(api.ref), acquired_at=at)
    journal = EventQuoteJournal(tmp_path / "pilot.sqlite3")
    pilot = RamResearchPilot(
        journal,
        started_at=at - timedelta(seconds=1),
        decision_interval_seconds=1,
        source_grant_refs={"DCE.I": "a" * 64},
    )
    assert not journal.path.exists()
    result = pilot.observe(fact)
    assert result["outcome"] == "NO_TRADE"
    assert journal.list_events()[0]["links"] == [{"kind": "source_grant", "reference": "a" * 64}]
    assert pilot.observe(replace(fact, acquired_at=at + timedelta(seconds=1))) is None
    changed = replace(
        fact,
        source_time=at + timedelta(seconds=1),
        acquired_at=at + timedelta(seconds=2),
        bid_size=Decimal("10"),
        ask_size=Decimal("1"),
    )
    assert pilot.observe(changed)["outcome"] == "DEFER"
    restarted = RamResearchPilot(journal, started_at=at + timedelta(seconds=2), decision_interval_seconds=1)
    assert (
        restarted.observe(
            replace(changed, source_time=at + timedelta(seconds=3), acquired_at=at + timedelta(seconds=3))
        )
        is None
    )
    assert len(journal.list_events()) == 2


def test_third_contract_stream_requires_explicit_grant_and_preserves_source():
    from dataclasses import replace

    api = API()
    api.ref.underlying_symbol = "SHFE.cu2703"
    configured_grant = replace(grant(), varieties=frozenset({"SHFE.CU"}))
    facts = []
    count = stream_tq_research_quotes(
        ("SHFE.cu2703",),
        grants=(configured_grant,),
        on_quote=facts.append,
        should_stop=lambda: api.polls >= 1,
        account="test",
        password="test",
        api_factory=lambda *_: api,
    )
    assert count == 1 and facts[0].actual_contract == "SHFE.cu2703"
    assert api.closed


def test_live_simulation_accepts_only_configured_exact_contract_before_sql():
    from futures_agent_os.adapters.live_pilot_simulation import LivePilotSimulation

    snapshot = SimpleNamespace(
        rule_resolution=SimpleNamespace(rule=SimpleNamespace(instrument=SimpleNamespace(reference_id="SHFE.CU2703")))
    )
    configured = LivePilotSimulation(instruments=("SHFE.CU2703",))
    configured.owner = SimpleNamespace(state=lambda _: SimpleNamespace(positions=(), pending_orders=()))
    assert configured.process(None, snapshot, None, assess=False) is None
    for other in (LivePilotSimulation(), LivePilotSimulation(instruments=("DCE.LH2701",))):
        with pytest.raises(ValueError, match="outside configured exact contracts"):
            other.process(None, snapshot, None, assess=False)
    with pytest.raises(ValueError, match="exact configured contracts"):
        LivePilotSimulation(instruments=("KQ.m@SHFE.cu",))
