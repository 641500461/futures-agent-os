"""Independent ARCH005 probes. Synthetic owner facts; fixture research only."""
# Imported pytest fixtures intentionally share their requested parameter names.
# ruff: noqa: F811

import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/integration"))
sys.path.insert(0, str(ROOT / "tests/contract"))
from test_arch_005_learning_postgresql import learning, canonical_setup, simulation_db, close_trade  # noqa: F401,E402
from arch004_market_fixture import _market, at  # noqa: E402
from futures_agent_os.learning_review.arch_learning import episode_source, read_learning_inputs  # noqa: E402


def test_actual_partial_exit_waits_for_all_fills(learning):
    db, runtime, intent, current, _, worker, _, clock = learning
    initial = current[0].market
    from dataclasses import replace

    current[0] = replace(current[0], market=_market(at(13), at(14), ask_size="2", same_rule_as=initial))
    # Explicit synthetic two-lot account configuration before any order exists.
    with db.begin() as c:
        c.execute(
            text("UPDATE fao.grok_simulation_account SET config=jsonb_set(config,'{maximum_lots_per_contract}','2')")
        )
    assert runtime.submit("independent-partial", intent, now=initial.as_of)["outcome"] == "RESOLVED"
    opened = _market(at(15), at(16), ask_size="2", same_rule_as=initial)
    runtime.market_event(opened, now=opened.as_of)
    with db.connect() as c:
        assert c.execute(text("SELECT quantity FROM fao.grok_simulation_lot")).scalar_one() == 2
    partial = _market(at(17), at(18), bid="5988", ask="5990", bid_size="1", same_rule_as=opened)
    runtime.market_event(partial, now=partial.as_of)
    assert worker.step()["status"] == "RETRY"
    with db.connect() as c:
        assert c.execute(text("SELECT quantity FROM fao.grok_simulation_lot")).scalar_one() == 1
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_episode")).scalar_one() == 0
    final = _market(at(19), at(20), bid="5988", ask="5990", same_rule_as=opened)
    runtime.market_event(final, now=final.as_of)
    from datetime import timedelta

    clock[0] += timedelta(seconds=2)
    assert worker.step()["status"] == "COMMITTED"
    with db.connect() as c:
        row = c.execute(text("SELECT episode_key,source FROM fao.arch_learning_episode")).mappings().one()
        assert len(row["source"]["exits"]) == 2
        assert row["source"] == episode_source(c, row["episode_key"])


def test_blocked_experiment_does_not_block_new_hard_stop(learning):
    db, runtime, intent, current, _, worker, backend, _ = learning
    from dataclasses import replace

    current[0] = replace(current[0], market=_market(at(13), at(14), ask_size="2", same_rule_as=current[0].market))
    with db.begin() as c:
        c.execute(
            text("UPDATE fao.grok_simulation_account SET config=jsonb_set(config,'{maximum_lots_per_contract}','2')")
        )
    assert runtime.submit("independent-two-lots", intent, now=at(14))["outcome"] == "RESOLVED"
    first = _market(at(15), at(16), same_rule_as=current[0].market)
    assert len(runtime.market_event(first, now=first.as_of)) == 1
    second = _market(at(17), at(18), same_rule_as=first)
    assert len(runtime.market_event(second, now=second.as_of)) == 1
    close_one = _market(at(19), at(20), bid="5988", ask="5990", bid_size="1", same_rule_as=second)
    assert len(runtime.market_event(close_one, now=close_one.as_of)) == 1
    worker.step()
    worker.step()
    entered, release = Event(), Event()
    original = backend.run

    def blocked(frozen):
        entered.set()
        assert release.wait(10)
        return original(frozen)

    backend.run = blocked
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(worker.step)
        assert entered.wait(3)
        stop = _market(at(21), at(22), bid="5987", ask="5989", same_rule_as=second)
        assert len(runtime.market_event(stop, now=stop.as_of)) == 1
        with db.connect() as c:
            assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0
        assert not future.done()
        release.set()
        assert future.result(timeout=3)["status"] == "COMMITTED"


def test_reader_never_crosses_account_instrument_or_pit(learning):
    db, _, intent, _, _, worker, _, clock = learning
    close_trade(learning)
    for _ in range(3):
        assert worker.step()["status"] == "COMMITTED"
    from uuid import uuid4
    from datetime import timedelta

    with db.connect() as c:
        common = dict(account_id=str(intent.plan.account_id), instrument=intent.plan.instrument, as_of=clock[0])
        assert len(read_learning_inputs(c, **common)) == 1
        assert read_learning_inputs(c, **{**common, "account_id": str(uuid4())}) == []
        assert read_learning_inputs(c, **{**common, "instrument": "SHFE.cu9999"}) == []
        assert read_learning_inputs(c, **{**common, "as_of": clock[0] - timedelta(microseconds=1)}) == []


def test_natural_main_candidate_cannot_omit_research_target():
    from datetime import UTC, datetime
    from test_arch_005_learning_consumer import context, call, ConsumerTransport

    now = datetime.now(UTC)
    ctx = context(now)
    del ctx["snapshot"]["research_binding"]
    transport = ConsumerTransport(candidate=True)
    assert call(now, ctx, transport)["status"] == "DEFERRED"
