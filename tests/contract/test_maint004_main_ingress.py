"""Main's ordinary runtime consumes fresh exact RAM sources under one scope."""

from dataclasses import replace
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from futures_agent_os.adapters.main_market_ingress import MainMarketIngress
from futures_agent_os.adapters.internal_deployment import InstalledSchedulerGroup, installed_scheduler
from futures_agent_os.shared_kernel import RecordedAt
from test_market_snapshot_contracts import snapshot, quote, at


def market():
    return snapshot(observations=(quote(event=at(14)),))


def test_ingress_calendar_keys_stay_stable_across_source_publications_and_cutoff():
    first = market()
    ingress = MainMarketIngress(account_id="account", decision_scope="scope", instruments=("SHFE.AG2606",))
    ingress.publish(first)
    before = ingress.events("SHFE.AG2606", first.as_of.value)
    assert len(before) == 1
    second = snapshot(
        as_of=RecordedAt.from_datetime(first.as_of.value + timedelta(seconds=1)),
        observations=(
            replace(
                first.active_observations[0],
                available_time=RecordedAt.from_datetime(first.as_of.value + timedelta(seconds=1)),
                ingested_at=RecordedAt.from_datetime(first.as_of.value + timedelta(seconds=1)),
            ),
        ),
    )
    ingress.publish(second)
    assert ingress.current("SHFE.AG2606", first.as_of) is first
    assert ingress.events("SHFE.AG2606", second.as_of.value)[0].key == before[0].key
    projection = ingress.projection(None, before[0], first.as_of.value)
    assert projection["quote_records"][0]["snapshot_id"] == str(first.snapshot_id)
    assert projection["quote_records"][0]["bid_size"] == "1"
    assert projection["execution_authority"] is False
    assert ingress.current("SHFE.AG2606", RecordedAt.from_datetime(first.as_of.value + timedelta(minutes=1))) is None


def test_ingress_refuses_cross_instrument_publication_and_scope_projection():
    ingress = MainMarketIngress(account_id="account", decision_scope="scope", instruments=("DCE.LH2701",))
    with pytest.raises(ValueError, match="in-scope"):
        ingress.publish(market())
    valid = MainMarketIngress(account_id="account", decision_scope="scope", instruments=("SHFE.AG2606",))
    valid.publish(market())
    event = valid.events("SHFE.AG2606", at(14).value)[0]
    with pytest.raises(ValueError, match="account/scope"):
        valid.projection(None, replace(event, decision_scope="other"), at(14).value)


def test_installed_group_routes_only_exact_owner_and_preserves_callback():
    calls = []
    callback = object()
    owner = SimpleNamespace(market_event=lambda value, **kwargs: calls.append((value, kwargs)) or ("fill",))
    scheduler = SimpleNamespace(instrument="SHFE.AG2606", owner=SimpleNamespace(plan_owner=owner))
    group = InstalledSchedulerGroup((scheduler,))
    current = market()
    assert group.market_event(current, now=current.as_of, record_evidence=callback) == ("fill",)
    assert calls == [(current, {"now": current.as_of, "record_evidence": callback})]
    with pytest.raises(ValueError, match="INSTRUMENT_UNAVAILABLE"):
        InstalledSchedulerGroup(()).market_event(current, now=current.as_of)


def test_installed_multi_scope_requires_live_ports_and_one_shared_scope(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    config = {
        "schema_version": "arch007-installed-runtime/2",
        "real_routing_enabled": False,
        "instruments": ["DCE.LH2701", "DCE.I2701"],
        "decision_scope": "shared",
        "account_id": "account",
    }
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="CURRENT_MARKET_AND_CALENDAR"):
        installed_scheduler(None, path, None, None)
    seen = []

    def build(engine, config, market, constitution, **ports):
        seen.append(config)
        return SimpleNamespace(instrument=config["instrument"])

    monkeypatch.setattr("futures_agent_os.adapters.internal_deployment._installed_scheduler_from_config", build)
    result = installed_scheduler(None, path, None, None, calendar_events=object(), market_projection=object())
    assert len(result.schedulers) == 2
    assert {item["decision_scope"] for item in seen} == {"shared"}
    assert {item["instrument"] for item in seen} == {"DCE.LH2701", "DCE.I2701"}


def test_review_only_uses_installed_main_without_fresh_quotes_or_execution(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from uuid import uuid4
    from test_arch_003_experts import coordinator, MemoryJournal, Transport
    from test_maint004_trade_review_context import snapshot as review_snapshot

    source = review_snapshot()
    source.update(
        account_id="isolated", decision_scope="research", review_only=True, quote_records=[], learning_inputs=[]
    )
    for review in source["trade_review_inputs"]:
        review.update(account_id="isolated", decision_scope="research")
    ref = source["trade_review_inputs"][0]["review_ref"]
    transport = Transport(candidate=False, change={"main_synthesize": {"evidence_refs": [ref]}})
    now = datetime.now(UTC)
    owner = coordinator(tmp_path, now, transport)
    journal = MemoryJournal()
    monkeypatch.setattr(
        "futures_agent_os.agent_orchestration.arch_experts.PostgresExpertJournal", lambda *args: journal
    )
    command = SimpleNamespace(run_id=uuid4())
    result = owner.review(command, source, now)
    assert transport.calls == ["main_synthesize"]
    assert result["decision"] == "NO_TRADE"
    assert result["candidate_ready"] is False and result["execution_authority"] is False
    assert result["trade_review_consumption"]["main_synthesize"]["review_refs"] == [ref]
    assert result["traces"]["main_synthesize"]["status"] == "COMPLETED"
    assert owner.review(command, source, now) == result
    assert transport.calls == ["main_synthesize"]
