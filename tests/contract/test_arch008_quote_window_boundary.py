"""Receipt minute rollover may use an earlier qualified pair at the same cutoff."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from futures_agent_os.agent_orchestration.strategy_data_requirements import (
    DataRequirement,
    FRESH_PREVIOUS_PAIR_ON_ROLLOVER,
    StrategyDataRegistry,
    _quote_facts,
    _quote_suffix_facts,
    _sufficient,
)
from test_arch_008_strategy_data_requirements import contract


CASES = (
    (
        "2026-11-30T14:50:03.110038+00:00",
        ("14:48:56.787000", "14:49:49.787000", "14:49:59.787000"),
        ("14:48:57.616722", "14:49:50.616657", "14:50:00.621608"),
    ),
    (
        "2026-12-01T01:40:01.080801+00:00",
        ("01:38:51.584000", "01:39:55.584000", "01:39:59.584000"),
        ("01:38:52.024690", "01:39:56.019603", "01:40:00.036040"),
    ),
)


def boundary_snapshot(case=CASES[0]):
    cutoff, events, receipts = case
    date = cutoff[:10]
    rows = []
    for index, (event, receipt) in enumerate(zip(events, receipts)):
        as_of = datetime.fromisoformat(f"{date}T{receipt}+00:00")
        rows.append(
            {
                "event_time": f"{date}T{event}+00:00",
                "as_of": as_of.isoformat(),
                "available_time": as_of.isoformat(),
                "sample_minute": as_of.replace(second=0, microsecond=0).isoformat(),
                "bid_price": "663",
                "ask_price": "663.5",
                "bid_size": "10",
                "ask_size": "20",
                "source_ref": "fixture:quote",
                "snapshot_sha256": str(index + 1) * 64,
                "observation_sha256": str(index + 4) * 64,
            }
        )
    return {
        "snapshot_at": cutoff,
        "instrument": "DCE.LH2701",
        "decision_scope": "main-lh-i-simulation",
        "source": "qualified_ram_q4_bid_ask_quotes",
        "trading_date": date,
        "session": "fixture:continuous",
        "phase_start": f"{date}T00:00:00+00:00",
        "phase_end": f"{date}T23:59:59+00:00",
        "research_quote_window": {
            "schema_version": "arch008-live-quote-window/1",
            "is_trade_bar": False,
            "requested_cutoff": cutoff,
            "instrument": "DCE.LH2701",
            "trading_date": date,
            "session": "fixture:continuous",
            "records": rows,
        },
    }


def declared():
    return contract(requirements=(DataRequirement("quotes", 60, 2, 90),))


def assess(data):
    definition = declared()
    return StrategyDataRegistry((definition,), quote_window_boundary_mode=FRESH_PREVIOUS_PAIR_ON_ROLLOVER).assess(
        definition.binding, data
    )


@pytest.mark.parametrize("case", CASES)
def test_exact_frozen_boundary_clocks_recover_original_earlier_pair_without_mutation(case):
    data = boundary_snapshot(case)
    before = deepcopy(data)
    (requirement,) = declared().requirements
    records = data["research_quote_window"]["records"]
    assert not _sufficient(_quote_suffix_facts(data, requirement, records), requirement, data)
    assert _quote_facts(data, requirement, boundary_mode=FRESH_PREVIOUS_PAIR_ON_ROLLOVER)["value"] == records[:-1]
    assert StrategyDataRegistry((declared(),)).assess(declared().binding, data)["status"] == "BLOCKED"
    assert assess(data)["status"] == "DATA_SUFFICIENT"
    assert data == before


@pytest.mark.parametrize("row_index", [0, 1, 2])
@pytest.mark.parametrize(
    "field,value",
    [
        ("available_time", "2099-01-01T00:00:00+00:00"),
        ("as_of", "2099-01-01T00:00:00+00:00"),
        ("sample_minute", "2026-11-30T14:45:00+00:00"),
        ("event_time", "2026-11-30T14:47:00+00:00"),
        ("source_ref", ""),
        ("snapshot_sha256", ""),
        ("observation_sha256", ""),
        ("bid_price", "NaN"),
        ("ask_price", "600"),
        ("bid_size", "-1"),
    ],
)
def test_invalid_rows_cannot_be_bypassed_by_boundary_fallback(row_index, field, value):
    data = boundary_snapshot()
    data["research_quote_window"]["records"][row_index][field] = value
    assert assess(data)["status"] == "BLOCKED"


@pytest.mark.parametrize(
    "field,value",
    [
        ("instrument", "DCE.I2701"),
        ("trading_date", "2026-11-29"),
        ("session", "other"),
        ("requested_cutoff", "2026-11-30T14:50:04+00:00"),
        ("is_trade_bar", True),
        ("schema_version", "other"),
    ],
)
def test_window_identity_still_fails_closed(field, value):
    data = boundary_snapshot()
    data["research_quote_window"][field] = value
    assert assess(data)["status"] == "BLOCKED"


def test_earlier_pair_must_remain_consecutive_distinct_and_fresh_at_original_cutoff():
    for mode in ("gap", "duplicate", "stale", "phase", "one_sample"):
        data = boundary_snapshot()
        rows = data["research_quote_window"]["records"]
        if mode == "gap":
            for key in ("sample_minute", "event_time", "available_time", "as_of"):
                rows[0][key] = (datetime.fromisoformat(rows[0][key]) - timedelta(minutes=1)).isoformat()
        elif mode == "duplicate":
            rows[0]["observation_sha256"] = rows[1]["observation_sha256"]
        elif mode == "stale":
            cutoff = (datetime.fromisoformat(data["snapshot_at"]) + timedelta(seconds=90)).isoformat()
            data["snapshot_at"] = data["research_quote_window"]["requested_cutoff"] = cutoff
        elif mode == "phase":
            data["phase_start"] = rows[1]["sample_minute"]
        else:
            data["research_quote_window"]["records"] = rows[1:]
        assert assess(data)["status"] == "BLOCKED", mode


def test_non_boundary_gap_and_legacy_facts_do_not_gain_prefix_search():
    data = boundary_snapshot()
    # Event in its receipt bucket, with a missing minute before it.
    row = data["research_quote_window"]["records"][-1]
    for key in ("sample_minute", "event_time", "as_of", "available_time"):
        row[key] = "2026-11-30T14:51:00+00:00"
    data["snapshot_at"] = data["research_quote_window"]["requested_cutoff"] = row["as_of"]
    assert assess(data)["status"] == "BLOCKED"
    from test_arch_008_strategy_data_requirements import snapshot

    legacy = snapshot()
    facts = legacy["research_fields"]["quotes"]
    facts["value"] = [0, 1, 2]
    facts["sample_times"] = ["2026-11-12T06:56:00+00:00", "2026-11-12T06:57:00+00:00", "2026-11-12T06:59:00+00:00"]
    assert assess(legacy)["status"] == "BLOCKED"


def test_configured_requirements_unchanged():
    requirement = declared().requirements[0]
    assert (requirement.min_samples, requirement.max_age_seconds) == (2, 90)
    # Other interval/count configurations retain the original suffix behavior.
    data = boundary_snapshot()
    for changed in (replace(requirement, min_samples=1), replace(requirement, duration_seconds=120)):
        assert _quote_facts(data, changed) == _quote_suffix_facts(
            data, changed, data["research_quote_window"]["records"]
        )


@pytest.mark.parametrize("mode", [None, True, 1, "", "unknown", [], {}])
def test_unknown_boundary_policy_modes_fail_closed(mode):
    with pytest.raises(ValueError, match="INVALID_QUOTE_WINDOW_BOUNDARY_MODE"):
        StrategyDataRegistry.from_policy({"quote_window_boundary_mode": mode})


def test_policy_mode_explicit_opt_in_and_default_legacy():
    from dataclasses import asdict

    policy = {"strategy_data_contracts": [asdict(declared())]}
    legacy = StrategyDataRegistry.from_policy(policy)
    assert legacy.assess(declared().binding, boundary_snapshot())["status"] == "BLOCKED"
    policy["quote_window_boundary_mode"] = FRESH_PREVIOUS_PAIR_ON_ROLLOVER
    opted = StrategyDataRegistry.from_policy(policy)
    assert opted.assess(declared().binding, boundary_snapshot())["status"] == "DATA_SUFFICIENT"
