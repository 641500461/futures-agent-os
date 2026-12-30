"""Offline contract checks, run with pytest on this file."""

import copy
import json
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
import pytest
import shortlist as m

FROZEN = json.loads(Path(".runtime/candidate-replay-20261201/frozen.json").read_text())
RUNS = [r for r in FROZEN["runs"] if r["instrument"] == m.INSTRUMENT]


def ready():
    return copy.deepcopy(
        next(r for r in RUNS if any(x["status"] == "CONDITIONAL_WATCH" for x in m.generate(r)["setups"]))
    )


def test_reproducible_archive_and_no_authority():
    a = m.audit(FROZEN)
    assert a == m.audit(copy.deepcopy(FROZEN))
    assert a["summary"]["original_candidate_ready"] == 0
    assert a["summary"]["conditional_watch_setups"] == 15
    assert a["summary"]["runs_with_conditional_watch"] == 12
    assert a["summary"]["watch_directions"] == {"LONG": 11, "SHORT": 4}
    assert a["summary"]["new_candidate_ready"] == 0
    for row in a["rows"]:
        for s in row["setups"]:
            assert s["candidate_ready"] is s["execution_authority"] is False


def test_generation_does_not_use_future_runs_or_model_reasoning():
    r = ready()
    before = m.generate(r)
    r["result"]["traces"] = {"strategy": {"output": {"decision": "CANDIDATE", "future_profit": "999999"}}}
    r["updated_at"] = "2099-01-01T00:00:00+00:00"
    assert m.generate(r) == before


@pytest.mark.parametrize("duration", [60, 300])
@pytest.mark.parametrize("field", ["available_at", "ingested_at", "published_at", "end"])
def test_late_bars_cannot_create_structure(duration, field):
    r = ready()
    s = r["snapshot"]
    future = (m.dt(s["snapshot_at"]) + timedelta(seconds=1)).isoformat()
    for b in s["research_bar_series"][str(duration)]["research_bars"]:
        b[field] = future
    assert m.generate(r)["setups"] == []


@pytest.mark.parametrize("duration", [60, 300])
def test_ineligible_series_not_used(duration):
    r = ready()
    r["snapshot"]["research_bar_series"][str(duration)]["research_bar_decision_eligible"] = False
    assert m.generate(r)["setups"] == []


def test_structure_costs_caps_expiry_and_refs():
    for r in RUNS:
        s = r["snapshot"]
        p = s["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]
        tick = D(p["tick_size"])
        for setup in m.generate(r)["setups"]:
            for k in ("trigger", "stop", "target", "maximum_entry_price"):
                assert D(setup[k]) % tick == 0
            assert m.dt(setup["expires_at"]) <= m.dt(s["phase_end"])
            assert m.dt(setup["expires_at"]) <= m.dt(s["snapshot_at"]) + timedelta(minutes=5)
            sign = D(1) if setup["direction"] == "LONG" else D(-1)
            assert sign * (D(setup["trigger"]) - D(setup["stop"])) > 0
            assert D(setup["estimated_stressed_target_net_cny"]) == m.net(
                p, D(setup["maximum_entry_price"]), D(setup["target"]), setup["direction"]
            )
            assert D(setup["estimated_stressed_stop_loss_cny"]) == -m.net(
                p, D(setup["maximum_entry_price"]), D(setup["stop"]), setup["direction"]
            )
            if setup["status"] == "CONDITIONAL_WATCH":
                assert 0 < D(setup["estimated_stressed_stop_loss_cny"]) <= D(setup["risk_cap_cny"])
                assert D(setup["estimated_stressed_target_net_cny"]) > 0
            assert all(m.dt(b["end"]) <= m.dt(s["snapshot_at"]) for b in setup["envelope_refs"])


def test_reducing_risk_capacity_rejects_instead_of_moving_stop():
    r = ready()
    before = m.generate(r)
    r["snapshot"]["risk_facts"]["available_risk"] = "0.01"
    after = m.generate(r)
    assert [s["stop"] for s in before["setups"]] == [s["stop"] for s in after["setups"]]
    assert all(s["status"] == "REJECTED" for s in after["setups"])


def test_insufficient_data_is_not_promoted():
    r = ready()
    r["result"]["strategy_data_assessment"]["status"] = "BLOCKED"
    assert m.generate(r)["setups"] == []


def test_non_tick_bar_excluded():
    r = ready()
    r["snapshot"]["research_bar_series"]["60"]["research_bars"][-1]["high"] = "10000.1"
    assert not m.generate(r)["setups"] or all(x["status"] == "REJECTED" for x in m.generate(r)["setups"])


def test_future_quotes_only_change_separate_sensitivity():
    data = copy.deepcopy(FROZEN)
    expected = [m.generate(r) for r in RUNS]
    for r in data["runs"]:
        r["snapshot"]["research_quote_window"]["records"] = []
    assert [m.generate(r) for r in data["runs"] if r["instrument"] == m.INSTRUMENT] == expected


def test_stress_increases_loss_decreases_payoff():
    for r in RUNS:
        p = r["snapshot"]["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]
        for s in m.generate(r)["setups"]:
            reward = [m.net(p, D(s["maximum_entry_price"]), D(s["target"]), s["direction"], i) for i in (0, 1, 2)]
            assert reward[0] > reward[1] > reward[2]


def test_exact_archive_trigger_observations_and_uncertainty():
    rows = [m.generate(r) for r in RUNS]
    witnesses = m.trigger_witnesses(FROZEN, rows)
    from collections import Counter

    assert Counter(x["status"] for x in witnesses) == {
        "NO_STORED_TRIGGER_WITNESS": 6,
        "OBSERVED_STOP_BEFORE_TRIGGER": 4,
        "OBSERVED_TRIGGER_WITHIN_ENTRY_LIMIT": 3,
        "OBSERVED_SPREAD_WIDENING": 1,
        "OBSERVED_GAP_BEYOND_ENTRY_LIMIT": 1,
    }
    setups = {(row["run_id"], s["direction"]): s for row in rows for s in row["setups"]}
    snapshots = {r["run_id"]: r["snapshot"] for r in RUNS}
    for w in witnesses:
        assert w["complete_path"] is False and w["execution_authority"] is False
        if "witness" in w:
            setup = setups[w["run_id"], w["direction"]]
            q = w["witness"]
            assert m.dt(snapshots[w["run_id"]]["snapshot_at"]) < m.dt(q["as_of"]) <= m.dt(setup["expires_at"])
        if w["status"] == "OBSERVED_TRIGGER_WITHIN_ENTRY_LIMIT":
            if w["direction"] == "LONG":
                assert D(q["bid"]) >= D(setup["trigger"]) and D(q["ask"]) <= D(setup["maximum_entry_price"])
            else:
                assert D(q["ask"]) <= D(setup["trigger"]) and D(q["bid"]) >= D(setup["maximum_entry_price"])


def test_observed_stop_prevents_later_trigger(monkeypatch):
    r = ready()
    row = m.generate(r)
    setup = next(s for s in row["setups"] if s["status"] == "CONDITIONAL_WATCH")
    row["setups"] = [setup]
    t = m.dt(r["snapshot"]["snapshot_at"])
    stop, trigger = D(setup["stop"]), D(setup["trigger"])
    long = setup["direction"] == "LONG"
    spread = D(setup["observed_ask"]) - D(setup["observed_bid"])
    first = (stop, stop + spread) if long else (stop - spread, stop)
    second = (trigger, trigger + spread) if long else (trigger - spread, trigger)
    market = {
        (r["snapshot"]["phase_start"], r["snapshot"]["phase_end"]): [
            ((t + timedelta(seconds=1), t + timedelta(seconds=1), "stop"), first),
            ((t + timedelta(seconds=2), t + timedelta(seconds=2), "trigger"), second),
        ]
    }
    monkeypatch.setattr(m, "observations", lambda _: market)
    w = m.trigger_witnesses({"runs": [r]}, [row])[0]
    assert w["status"] == "OBSERVED_STOP_BEFORE_TRIGGER"
    assert w["observations_checked"] == 1


def test_sample_outside_expiry_cannot_witness(monkeypatch):
    r = ready()
    row = m.generate(r)
    setup = next(s for s in row["setups"] if s["status"] == "CONDITIONAL_WATCH")
    row["setups"] = [setup]
    expiry = m.dt(setup["expires_at"])
    trigger = D(setup["trigger"])
    spread = D(setup["observed_ask"]) - D(setup["observed_bid"])
    prices = (trigger, trigger + spread) if setup["direction"] == "LONG" else (trigger - spread, trigger)
    market = {
        (r["snapshot"]["phase_start"], r["snapshot"]["phase_end"]): [
            ((expiry + timedelta(microseconds=1), expiry + timedelta(microseconds=1), "late"), prices)
        ]
    }
    monkeypatch.setattr(m, "observations", lambda _: market)
    w = m.trigger_witnesses({"runs": [r]}, [row])[0]
    assert w["status"] == "NO_STORED_TRIGGER_WITNESS" and w["observations_checked"] == 0
