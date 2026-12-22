"""Synthetic bar policies verify the graph. The fixtures never qualify a market."""

from copy import deepcopy
from datetime import datetime, timedelta
import json

import pytest

from futures_agent_os.agent_orchestration import bar_review as qr
from futures_agent_os.agent_orchestration.arch_experts import ExpertShadowCoordinator
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.bar_candidate import PULLBACK, BREAKOUT, VERSION
from futures_agent_os.agent_orchestration.universe_authority import INSTRUMENTS
from test_arch_003_experts import MemoryJournal, Transport
from test_arch_008_strategy_data_graph import graph
from test_multiframe_candidate import PARAMS, history, candle, reflect


def fixture_policy(arm=PULLBACK, *, passed=True, reviewed=True):
    base = {
        "mode": "DETERMINISTIC",
        "registered": True,
        "policy_ref": "fixture:local",
        "version": 1,
        "scope": "TEN_CONTRACT_LOCAL_SIMULATION_ONLY",
        "execution_authority": False,
        "direct_strategy_instruments": sorted(qr.DIRECT_INSTRUMENTS),
        "strategy_data_contracts": [
            {"strategy_ref": "fixture:strategy", "instrument": i, "decision_scope": qr.SCOPE} for i in INSTRUMENTS
        ],
    }
    screens = {}
    for i in INSTRUMENTS:
        period = dict(dates=30, observed=30, closed=15, net_cny="150", source_gaps=0, unresolved=0)
        history = dict(
            version=VERSION,
            instrument=i,
            strategy=arm,
            through="2026-10-15",
            development=dict(period),
            first=dict(period, net_cny="150" if passed else "-30"),
            second=dict(period),
            matched=30,
            matched_opposite_net_cny="-250",
            two_ticks_net_cny="50",
            delay_240s_net_cny="40",
            gap_trades=0,
            loss_over_cap=0,
            lower_daily_mean_cny="1",
            drawdown_cny="50",
            basis="Synthetic",
        )
        screens[i] = dict(
            arm=arm,
            status="RESEARCH_PASS" if passed else "HOLD",
            reasons=[] if passed else ["FIRST_NONPOSITIVE"],
            history=history,
        )
    costs = {i: dict(name=i, parameters=PARAMS, cap="998.664087000") for i in INSTRUMENTS}
    return qr.prepare_policy(
        base,
        screens,
        costs,
        evidence_ref="fixture:history",
        approvals={i: "fixture:independent" for i in INSTRUMENTS} if reviewed else {},
    )


def attach_bars(s, now, arm, short, shift=0):
    from datetime import date
    from types import SimpleNamespace
    from unittest.mock import patch

    from futures_agent_os.agent_orchestration import bar_inputs
    from futures_agent_os.agent_orchestration.research_proposals import InstalledResearchProjection

    history_bars, _ = history(arm, short)
    target = date.fromisoformat(s["trading_date"])
    start = datetime.fromisoformat(s["phase_start"])
    days = []
    prior = target
    while len(days) < 12:
        prior -= timedelta(days=1)
        if prior.weekday() < 5:
            days.insert(0, prior)
    daily = candle(100, 104, 99, 103)
    if short:
        daily = reflect(daily)

    # Synthetic, already published Q2 rows entering through the production projection.
    def read(_c, _root, *, instrument, as_of, duration_seconds, **options):
        intra = duration_seconds == 60
        assert instrument == s["instrument"] and as_of == now
        assert ("phase_start" in options and "phase_end" in options) is intra
        assert options["min_bars"] == options["max_bars"] == (30 if intra else 12)
        records = []
        window = history_bars if intra else [daily] * len(days)
        for idx, c in enumerate(window):
            if intra:
                t = start + timedelta(minutes=idx)
                end = t + timedelta(minutes=1)
            else:
                t = start - timedelta(days=(target - days[idx]).days)
                end = t + timedelta(hours=6)
            r = dict(
                id=idx,
                start=t.isoformat(),
                end=end.isoformat(),
                available_at=now.isoformat(),
                ingested_at=now.isoformat(),
                published_at=now.isoformat(),
                source_ref="research-bar:synthetic",
                manifest_sha256="d" * 64,
                trading_date=s["trading_date"] if intra else days[idx].isoformat(),
                session=s["session"] if intra else "TRADING_DAY",
                phase_start=s["phase_start"] if intra else t.isoformat(),
                phase_end=s["phase_end"] if intra else end.isoformat(),
                expected_next_start=end.isoformat(),
                volume=str(c.volume),
                open_oi="1",
                close_oi="1",
                opaque="PRIVATE_SENTINEL",
                **{k: str(getattr(c, k) + shift) for k in ("open", "high", "low", "close")},
            )
            if not intra:
                successor = (days + [target])[idx + 1]
                r.update(
                    next_trading_date=successor.isoformat(),
                    expected_next_start=(start - timedelta(days=(target - successor).days)).isoformat(),
                    calendar_revision_ref="fixture",
                    provider_label_semantics="CST_TRADING_DATE_MIDNIGHT",
                )
            records.append(r)
        return dict(
            research_bars=records,
            research_bar_status="READY",
            research_bar_source_refs=["research-bar:synthetic"],
            research_bar_purpose="RESEARCH",
            research_bar_quality="Q2_RESEARCH",
            research_bar_execution_authority=False,
            research_bar_permitted_uses=["SIMULATION_DECISION", "RESEARCH"],
            research_bar_decision_eligible=True,
            research_bar_coverage=dict(
                instrument=instrument,
                count=len(records),
                duration_seconds=duration_seconds,
                cutoff=now.isoformat(),
                selection_scope="EXACT_SOURCE_PHASE" if intra else "AVAILABLE_HISTORY",
            ),
        )

    reader = InstalledResearchProjection(
        account_id=s["account_id"],
        strategy_ref="fixture:strategy",
        proposals_enabled=False,
        bar_config=bar_inputs.config("unused"),
    )
    event = SimpleNamespace(
        instrument=s["instrument"], phase_start=start, phase_end=datetime.fromisoformat(s["phase_end"])
    )
    with patch("futures_agent_os.adapters.tqsdk_research_bars.read_research_bars", read):
        s.update(reader(None, event, now))


def bar_graph(path, instrument="DCE.I2701", *, arm=PULLBACK, short=False, transport=None, policy=None):
    transport = transport or Transport()
    old, s, now, _ = graph(path, transport)
    # The historical screen waits for a three-second observation window.
    if now.second < 3:
        now -= timedelta(seconds=3)
        s["snapshot_at"] = now.isoformat()
        for key in ("portfolio_facts", "risk_facts"):
            s[key].update(as_of=now.isoformat(), available_at=now.isoformat())
    installed = json.loads(old.registry.path.read_text())
    installed["activation"]["decision_scope"] = qr.SCOPE
    old.registry.path.write_text(json.dumps(installed))
    start = now.replace(second=0, microsecond=0) - timedelta(minutes=30)
    s.pop("research_fields")
    s.update(
        instrument=instrument,
        decision_scope=qr.SCOPE,
        trading_date=s["trading_day"],
        session=s["session_id"],
        phase_start=start.isoformat(),
        phase_end=(start + timedelta(minutes=75)).isoformat(),
        max_quote_age_seconds=30,
        owner_facts_status="AVAILABLE",
        owner_facts_missing=[],
    )
    for key in ("portfolio_facts", "risk_facts"):
        s[key]["decision_scope"] = qr.SCOPE
    s["portfolio_facts"]["pending_orders"] = []
    s["risk_facts"].update(limits=dict(max_quantity="1", single_request_cap="998.664087000"), available_risk="500")
    attach_bars(s, now, arm, short)
    entry = history(arm, short)[0][-1].close
    rows = [
        dict(
            event_time=now.isoformat(),
            available_time=now.isoformat(),
            as_of=now.isoformat(),
            sample_minute=now.replace(second=0, microsecond=0).isoformat(),
            snapshot_sha256=digest(["snapshot", 1]),
            observation_sha256=digest(["obs", 1]),
            source_ref="tqsdk:quote:v1",
            bid_price=str(entry if short else entry - 1),
            ask_price=str(entry + 1 if short else entry),
            bid_size="5",
            ask_size="8",
            opaque="PRIVATE_SENTINEL",
        )
    ]
    s["quote_records"] = [dict(rows[-1])]
    s["research_quote_window"] = dict(
        records=rows,
        schema_version="arch008-live-quote-window/1",
        is_trade_bar=False,
        requested_cutoff=now.isoformat(),
        instrument=instrument,
        trading_date=s["trading_date"],
        session=s["session"],
    )
    s["proposal_reference_inputs"] = dict(
        governed_simulation=dict(
            calculation_status="AVAILABLE_REFERENCE_ESTIMATE",
            rule_binding=dict(
                instrument=instrument,
                snapshot_sha256=rows[-1]["snapshot_sha256"],
                rule_sha256="d" * 64,
                parameters=deepcopy(PARAMS),
            ),
        )
    )
    expert = ExpertShadowCoordinator(
        old.registry, transport, None, policy if policy is not None else fixture_policy(arm)
    )
    return expert, s, now, transport


@pytest.mark.parametrize("instrument", INSTRUMENTS)
@pytest.mark.parametrize(("arm", "short"), [(PULLBACK, False), (BREAKOUT, True)])
def test_candidate_never_comes_from_model_and_all_reviews_required(tmp_path, instrument, arm, short):
    expert, s, now, t = bar_graph(tmp_path, instrument, arm=arm, short=short)
    journal = MemoryJournal()
    before = deepcopy(s)
    result = expert.run(s, now, journal, "ten-scan")
    assert result["candidate_ready"], (result.get("failure_code"), result.get("summary"), result.get("data_gaps"))
    assert result["execution_authority"] is False and not result["side_effects"]
    assert result["deterministic_entry"]["candidate"]["direction"] == ("SHORT" if short else "LONG")
    assert result["deterministic_entry"]["strategy"] == arm
    assert result["selection_dispatch"] == dict(status="NOT_INVOKED", reason=qr.KIND)
    assert result["traces"]["strategy"]["implementation_kind"] == qr.KIND
    assert result["usage"]["new_provider_turns"] == 4
    assert t.calls == ["pre_trade_critic", "portfolio", "risk_analyst", "main_synthesize"]
    for x in t.inputs.values():
        assert "PRIVATE_SENTINEL" not in json.dumps(x)
        assert qr.KEY not in json.dumps(x) and "strategy_data_contracts" not in json.dumps(x)
        assert not {"quote_records", "research_quote_window", "proposal_reference_inputs"} & x["snapshot"].keys()
        assert x["proposal_review"]["strategy"] == arm
        assert "research_bar_series" not in x["snapshot"]
        assert x["proposal_review"]["frames"]["week_vote"] == (-1 if short else 1)
        assert x["proposal_review"]["historical_evidence"]["instrument"] == instrument
        assert x["proposal_review"]["historical_evidence"]["first"]["closed"] == 15
        assert x["proposal_review"]["can_change_economics"] is False
    assert s == before
    replay = expert.run(s, now, journal, "ten-scan")
    assert replay["candidate_ready"] and replay["usage"]["new_provider_turns"] == 0
    assert len(t.calls) == 4


def test_all_reviewers_use_only_screened_suffix_and_policy_header(tmp_path):
    policy = fixture_policy()
    policy[qr.KEY]["instruments"]["DCE.LH2701"]["history"]["basis"] = "OTHER_CONTRACT_PRIVATE"
    assert policy["quote_window_boundary_mode"] == "STRICT_LATEST_SUFFIX"
    expert, snapshot, now, transport = bar_graph(tmp_path, policy=policy)
    rows = snapshot["research_quote_window"]["records"]
    # Deliberately unusable, older observations cannot change qualified suffix statistics.
    rows[:0] = [dict(rows[0], ask_price="9000", bid_price="8999")] * 5
    before = deepcopy(snapshot)
    result = expert.run(snapshot, now, MemoryJournal(), "suffix")
    assert result["candidate_ready"], result.get("summary")
    assert result["execution_policy"][qr.KEY] == policy[qr.KEY]
    assert snapshot == before
    for ctx in transport.inputs.values():
        assert "OTHER_CONTRACT_PRIVATE" not in json.dumps(ctx)
        assert ctx["snapshot"]["local_market_summary"]["sample_count"] == 1
        assert "window_evidence" not in ctx["snapshot"]
        assert "research_bar_series" not in ctx["snapshot"]
        assert ctx["proposal_review"]["sample_count"] == 30
        assert ctx["proposal_review"]["frames"]["day_vote"] == 1
        if "execution_policy" in ctx:
            assert ctx["execution_policy"]["policy_ref"] == VERSION
            assert ctx["execution_policy"]["execution_authority"] is False


def test_screened_enqueue_and_source_cutoff_preserve_calendar_identity(tmp_path):
    from futures_agent_os.agent_orchestration.internal_runtime import InternalScheduler
    from types import SimpleNamespace

    expert, s, now, _ = bar_graph(tmp_path)
    due = now.replace(second=0, microsecond=0)
    event = SimpleNamespace(scheduled_for=due, phase_start=due - timedelta(minutes=20))
    scheduler = InternalScheduler.__new__(InternalScheduler)
    scheduler.first_schedule_delay_seconds = 90
    assert scheduler._schedule_ready(event, due)  # legacy rounds retain their clock
    scheduler.screened_schedule_delay_seconds = qr.OBSERVATION_SECONDS
    before = due + timedelta(seconds=2, microseconds=999999)
    assert not scheduler._schedule_ready(event, before)
    assert scheduler._schedule_ready(event, due + timedelta(seconds=3))
    assert event.scheduled_for == due
    event.phase_start = due
    assert not scheduler._schedule_ready(event, due + timedelta(seconds=89))
    assert scheduler._schedule_ready(event, due + timedelta(seconds=90))
    # An earlier source-triggered or recovered snapshot cannot bypass the same floor.
    s["snapshot_at"] = before.isoformat()
    binding = qr.binding(s, expert.execution_policy)
    assessment = expert.strategy_data_registry.assess(binding, s)
    evaluation = qr.evaluate(s, expert.execution_policy, assessment)
    assert evaluation["input_failure"] == "BEFORE_SCREENED_CUTOFF" and not evaluation["candidate"]


@pytest.mark.parametrize(
    "issue",
    [
        "not_passed",
        "no_review",
        "missing_record",
        "version",
        "mismatch",
        "rejected",
        "cutoff",
        "book",
        "stale",
        "discontinuous",
        "sizes",
        "binding",
        "tick",
        "risk",
        "phase",
        "future",
        "foreign",
        "tampered_contract",
        "window_source",
        "wrong_mode",
        "no_config",
        "unregistered",
        "fee",
        "invalid_record",
        "prior_minute",
        "unapproved_base",
    ],
)
def test_incomplete_or_unapproved_round_does_not_fall_back(tmp_path, issue):
    policy = fixture_policy(passed=issue != "not_passed", reviewed=issue not in {"not_passed", "no_review"})
    i = "DCE.I2701"
    entries = policy[qr.KEY]["instruments"]
    if issue == "missing_record":
        del entries[i]
    elif issue == "version":
        policy[qr.KEY]["version"] = "old"
    elif issue == "no_config":
        del policy[qr.KEY]
    elif issue == "invalid_record":
        entries[i] = None
    elif issue == "wrong_mode":
        policy["scope"] = "LH2701_I2701_LOCAL_SIMULATION_ONLY"
    elif issue == "mismatch":
        entries[i] = entries["DCE.LH2701"]
    elif issue == "tampered_contract":
        next(c for c in policy["strategy_data_contracts"] if c["instrument"] == i)["requirements"][0]["min_samples"] = 1
    elif issue == "unregistered":
        policy["registered"] = False
    elif issue == "unapproved_base":
        policy["execution_authority"] = True
    expert, s, now, t = bar_graph(tmp_path, i, policy=policy)
    rows = s["research_quote_window"]["records"]
    rule = s["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]
    if issue == "rejected":
        s["research_experiment_results"] = [{"binding": entries[i]["research_binding"], "verdict": "REJECT"}]
    elif issue == "cutoff":
        s["research_quote_window"]["requested_cutoff"] = (now + timedelta(seconds=1)).isoformat()
    elif issue == "book":
        s["quote_records"][0]["bid_price"] = "1000"
    elif issue == "stale":
        s["max_quote_age_seconds"] = -1
    elif issue == "discontinuous":
        s["research_bar_series"]["60"]["research_bars"].pop(6)
    elif issue == "sizes":
        rows[-1]["ask_size"] = "0"
    elif issue == "tick":
        rows[-1]["ask_price"] = "108.1"
    elif issue == "binding":
        rule["snapshot_sha256"] = "e" * 64
    elif issue == "risk":
        s["risk_facts"]["available_risk"] = "1"
    elif issue == "phase":
        s["phase_end"] = (now + timedelta(minutes=5)).isoformat()
    elif issue == "future":
        rows[-1]["available_time"] = (now + timedelta(seconds=1)).isoformat()
    elif issue == "foreign":
        rule["instrument"] = "DCE.LH2701"
    elif issue == "window_source":
        rows[0]["source_ref"] = "unqualified:row"
    elif issue == "fee":
        rule["parameters"]["fees"]["open"]["value"] = "0.5"
    elif issue == "prior_minute":
        rows[-1]["event_time"] = (now.replace(second=0, microsecond=0) - timedelta(seconds=1)).isoformat()
    result = expert.run(s, now, MemoryJournal(), "bad-ten")
    assert not result["candidate_ready"]
    assert not t.calls, issue
    assert not result.get("deterministic_entry", {}).get("candidate")


@pytest.mark.parametrize("role", ["pre_trade_critic", "portfolio", "risk_analyst", "main_synthesize"])
def test_model_can_decline_only(tmp_path, role):
    t = Transport(change={role: {"decision": "DEFER"}})
    expert, s, now, _ = bar_graph(tmp_path, transport=t)
    result = expert.run(s, now, MemoryJournal(), "defer")
    assert not result["candidate_ready"]
    assert result["deterministic_entry"]["candidate"]
    assert role in t.calls and "strategy" not in t.calls
    if role == "pre_trade_critic":
        assert "portfolio" not in t.calls


def test_held_policy_records_research_only_no_model(tmp_path):
    expert, s, now, t = bar_graph(tmp_path, policy=fixture_policy(passed=False, reviewed=False))
    result = expert.run(s, now, MemoryJournal(), "hold-ten")
    assert not result["candidate_ready"] and not t.calls
    assert result["decision"] == "DEFER"
    assert result["deterministic_entry"]["input_failure"] == "HISTORICAL_SCREEN_NOT_PASSED"
    assert "未通过" in result["summary"]
    assert result["deterministic_entry"]["version"] == VERSION
    with pytest.raises(ValueError):
        fixture_policy(passed=False, reviewed=True)


def test_only_a_complete_market_evaluation_can_say_no_trade(tmp_path):
    expert, s, now, t = bar_graph(tmp_path)
    rows = s["research_quote_window"]["records"]
    s["research_bar_series"]["60"]["research_bars"][-1]["close"] = "100"
    no_signal = expert.run(s, now, MemoryJournal(), "observed-flat")
    assert no_signal["decision"] == "NO_TRADE" and not no_signal["candidate_ready"]
    assert not no_signal["deterministic_entry"].get("input_failure")
    rows.pop(0)
    missing = expert.run(s, now, MemoryJournal(), "missing-data")
    assert missing["decision"] == "DEFER" and not missing["candidate_ready"]
    assert missing["deterministic_entry"]["input_failure"] == "STRATEGY_DATA_REQUIREMENTS_UNSATISFIED"
    assert not t.calls


@pytest.mark.parametrize(
    ("offset", "expected"),
    [(31, "OFF_SCREENED_MINUTE"), (110, "INSUFFICIENT_PHASE_TIME"), (120, "OUTSIDE_SCREENED_PHASE")],
)
def test_night_contract_does_not_extend_the_tested_phase(tmp_path, offset, expected):
    expert, s, now, t = bar_graph(tmp_path, "SHFE.AU2702")
    start = now.replace(second=0, microsecond=0) - timedelta(minutes=offset)
    s.update(phase_start=start.isoformat(), phase_end=(start + timedelta(minutes=330)).isoformat())
    result = expert.run(s, now, MemoryJournal(), "night")
    assert result["deterministic_entry"]["input_failure"] == expected
    assert not result["candidate_ready"] and not t.calls


@pytest.mark.parametrize(("seconds", "reason"), [(2, "BEFORE_SCREENED_CUTOFF"), (3, "CURRENT_MINUTE_NOT_OBSERVED")])
def test_recent_quote_from_previous_minute_does_not_replace_current_sample(tmp_path, seconds, reason):
    expert, s, _, _ = bar_graph(tmp_path)
    records = s["research_quote_window"]["records"]
    for row in records:
        sample = datetime.fromisoformat(row["sample_minute"])
        at = (sample - timedelta(seconds=1)).isoformat()
        row.update(
            sample_minute=(sample - timedelta(minutes=1)).isoformat(), event_time=at, available_time=at, as_of=at
        )
    s["quote_records"] = [dict(records[-1])]
    s["snapshot_at"] = (sample + timedelta(seconds=seconds)).isoformat()
    s["research_quote_window"]["requested_cutoff"] = s["snapshot_at"]
    s["research_fields"]["ohlcv"]["available_at"] = s["snapshot_at"]
    assessment = expert.strategy_data_registry.assess(qr.binding(s, expert.execution_policy), s)
    result = qr.evaluate(s, expert.execution_policy, assessment)
    assert not result["candidate"] and result["input_failure"] == reason


@pytest.mark.parametrize(
    "fault",
    [
        "foreign",
        "future",
        "missing",
        "negative",
        "low_count",
        "draw",
        "coverage",
        "opposite",
        "delay",
        "gap",
        "cost",
        "cap",
        "nan",
        "incomplete_history",
        "negative_drawdown",
        "malformed_cost",
        "approximate_count",
        "unrelated_data",
        "missing_review",
    ],
)
def test_pass_flag_alone_cannot_route_validation_to_a_model(tmp_path, fault):
    policy = fixture_policy()
    item = policy[qr.KEY]["instruments"]["DCE.I2701"]
    history = item["history"]
    if fault == "foreign":
        history["instrument"] = "DCE.LH2701"
    elif fault == "future":
        history["through"] = "2027-01-01"
    elif fault == "missing":
        del item["history"]
    elif fault == "negative":
        history["first"]["net_cny"] = "-5"
    elif fault == "low_count":
        history["second"]["closed"] = 9
    elif fault == "draw":
        history["lower_daily_mean_cny"] = "0"
    elif fault == "coverage":
        history["first"]["observed"] = 21
    elif fault == "opposite":
        history["matched_opposite_net_cny"] = "500"
    elif fault == "delay":
        history["delay_240s_net_cny"] = "-1"
    elif fault == "gap":
        history["gap_trades"] = 1
    elif fault == "cost":
        history["two_ticks_net_cny"] = "0"
    elif fault == "cap":
        history["loss_over_cap"] = 1
    elif fault == "nan":
        history["lower_daily_mean_cny"] = "NaN"
    elif fault == "incomplete_history":
        del history["development"]["closed"]
    elif fault == "negative_drawdown":
        history["drawdown_cny"] = "-1"
    elif fault == "malformed_cost":
        history["two_ticks_net_cny"] = True
    elif fault == "approximate_count":
        history["matched"] = 30.0
    elif fault == "unrelated_data":
        history["second"]["raw"] = ["OUT_OF_SCOPE"]
    elif fault == "missing_review":
        item["independent_review_ref"] = None
    expert, s, now, t = bar_graph(tmp_path, policy=policy)
    result = expert.run(s, now, MemoryJournal(), "invalid-proof")
    assert not result["candidate_ready"] and not t.calls


@pytest.mark.parametrize(
    "issue",
    [
        "absent",
        "future_day",
        "successor",
        "unlicensed",
        "synthetic_source",
        "crossed_days",
        "revision",
        "not_final",
        "late_daily",
        "late_minute",
        "session",
        "sequence",
        "minute_cut",
        "changed_snapshot",
        "stale_sample",
        "wrong_symbol",
        "primary",
        "partial_day",
        "primary_permission",
        "bar_zero",
        "wrong_day_end",
    ],
)
def test_ineligible_or_noncausal_bar_material_never_reaches_a_reviewer(tmp_path, issue):
    expert, s, now, t = bar_graph(tmp_path)
    series = s["research_bar_series"]
    daily = series["86400"]
    days = daily["research_bars"]
    minutes = series["60"]["research_bars"]
    if issue == "absent":
        del series["86400"]
    elif issue == "future_day":
        days[-1]["trading_date"] = s["trading_date"]
    elif issue == "successor":
        days[-1].pop("next_trading_date")
    elif issue == "unlicensed":
        daily["research_bar_permitted_uses"] = ["RESEARCH"]
    elif issue == "synthetic_source":
        days[-1]["source_ref"] = "tqsdk:quote:v1"
    elif issue == "crossed_days":
        days[-2]["expected_next_start"] = days[-1]["end"]
    elif issue == "revision":
        days[-2]["calendar_revision_ref"] = ""
    elif issue == "not_final":
        minutes[-1]["end"] = (now + timedelta(minutes=1)).isoformat()
    elif issue == "late_daily":
        days[-1]["published_at"] = (now + timedelta(microseconds=1)).isoformat()
    elif issue == "late_minute":
        minutes[1]["ingested_at"] = (now + timedelta(microseconds=1)).isoformat()
    elif issue == "session":
        minutes[4]["session"] = "foreign"
    elif issue == "sequence":
        days[-4]["id"] += 1
    elif issue == "minute_cut":
        series["60"]["research_bar_coverage"]["cutoff"] = (now - timedelta(microseconds=1)).isoformat()
    elif issue == "changed_snapshot":
        s["research_fields"]["ohlcv"]["value"] = deepcopy(minutes)
        minutes[-8]["high"] = "501"
    elif issue == "stale_sample":
        s["research_fields"]["ohlcv"]["sample_times"][-1] = minutes[-2]["end"]
    elif issue == "wrong_symbol":
        daily["research_bar_coverage"]["instrument"] = "wrong"
    elif issue == "primary":
        s["research_bar_primary_duration_seconds"] = 300
    elif issue == "partial_day":
        days.pop(0)
    elif issue == "primary_permission":
        series["60"]["research_bar_decision_eligible"] = False
    elif issue == "bar_zero":
        minutes[-1]["volume"] = "0"
    elif issue == "wrong_day_end":
        days[-1]["expected_next_start"] = (now + timedelta(seconds=1)).isoformat()
    result = expert.run(s, now, MemoryJournal(), "invalid-bar")
    assert result["decision"] == "DEFER" and not result["candidate_ready"]
    assert not t.calls and not result.get("deterministic_entry", {}).get("candidate")


def test_current_quote_cannot_create_or_change_a_bar_signal(tmp_path):
    expert, s, now, t = bar_graph(tmp_path)
    b = qr.binding(s, expert.execution_policy)

    def read():
        return qr.evaluate(s, expert.execution_policy, expert.strategy_data_registry.assess(b, s))

    fixed = read()["candidate"]
    assert fixed
    row = s["research_quote_window"]["records"][-1]
    row.update(bid_size="1", ask_size="100", bid_price="101", ask_price="102")
    s["quote_records"] = [dict(row)]
    assert read()["candidate"] == fixed
    row.update(bid_price=fixed["stop"], ask_price=str(int(fixed["stop"]) + 1))
    s["quote_records"] = [dict(row)]
    assert read()["input_failure"] == "BARRIER_ALREADY_REACHED" and not t.calls
