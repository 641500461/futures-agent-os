"""Historical opening warm-up, invoking existing pure strategy-data predicate."""

import csv
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone, timedelta
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(".runtime/pork-imbalance-20261201")
NS = 10**9
sys.path.insert(0, str(HERE.parent / "candidate-proposal-fix"))
from lh_minute_replay import load, PROTOCOL as MINUTE_PROTOCOL  # noqa: E402 - sibling evidence directory added above
from futures_agent_os.agent_orchestration import strategy_data_requirements as predicates  # noqa: E402 - sibling evidence directory added above

P = json.loads((HERE / "protocol.json").read_text())
POLICY_SOURCE = Path(".runtime/candidate-replay-20261201/frozen.json")
policy = json.loads(POLICY_SOURCE.read_text())["execution_policy"]
policy = dict(policy, quote_window_boundary_mode=predicates.FRESH_PREVIOUS_PAIR_ON_ROLLOVER)
REGISTRY = predicates.StrategyDataRegistry.from_policy(policy)
CONTRACT = next(c for c in REGISTRY.contracts if c.instrument == P["instrument"])
assert len(CONTRACT.requirements) == 1
assert (
    CONTRACT.requirements[0].field,
    CONTRACT.requirements[0].duration_seconds,
    CONTRACT.requirements[0].min_samples,
    CONTRACT.requirements[0].max_age_seconds,
) == ("quotes", 60, 2, 90)


def digest(v):
    return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def stamp(x):
    return int(x.timestamp()) * NS


def iso(ns):
    return (datetime.fromtimestamp(ns // NS, timezone.utc) + timedelta(microseconds=(ns % NS) // 1000)).isoformat()


def read_quotes(path):
    out = []
    prior = 0
    priorid = None
    bad = 0
    count = 0
    for r in csv.DictReader(path.open()):
        event, seq = int(r["datetime"]), int(r["id"])
        assert event > prior and (priorid is None or seq > priorid)
        prior, priorid = event, seq
        count += 1
        try:
            bid, ask, bq, aq = (D(r[k]) for k in ("bid_price1", "ask_price1", "bid_volume1", "ask_volume1"))
        except Exception:
            bad += 1
            continue
        if (
            not all(v.is_finite() for v in (bid, ask, bq, aq))
            or not (0 < bid <= ask and bq >= 0 and aq >= 0)
            or bid % 5
            or ask % 5
        ):
            bad += 1
            continue
        out.append((event, bid, ask, bq, aq, seq))
    return out, dict(raw_rows=count, format_eligible_rows=len(out), format_rejected_rows=bad)


def snapshot(phase, quotes, delay):
    start, end = phase["start_ns"], phase["end_ns"]
    cutoff = start + delay * NS
    byminute = {}
    seen = 0
    for event, bid, ask, bq, aq, seq in quotes:
        if not start <= event <= cutoff or event >= end:
            continue
        seen += 1
        bucket = event // (60 * NS)
        record = dict(
            event_time=iso(event),
            available_time=iso(event),
            as_of=iso(event),
            sample_minute=iso(bucket * 60 * NS),
            bid_price=str(bid),
            ask_price=str(ask),
            bid_size=str(bq),
            ask_size=str(aq),
            source_ref=f"historical-LH2701-csv:tick-id:{seq}",
        )
        fingerprint = digest(dict(record, exact_source_event_ns=event))
        record.update(snapshot_sha256=fingerprint, observation_sha256=fingerprint)
        byminute[bucket] = record
    records = [byminute[k] for k in sorted(byminute)]
    session = "HISTORICAL_RESEARCH_PHASE:" + iso(start)
    s = dict(
        instrument=P["instrument"],
        decision_scope=CONTRACT.decision_scope,
        source=CONTRACT.source,
        snapshot_at=iso(cutoff),
        phase_start=iso(start),
        phase_end=iso(end),
        session=session,
        trading_date=phase["day"],
        purpose="RESEARCH",
        execution_authority=False,
        historical_constructed_format_only=True,
        quality_level="HISTORICAL_RESEARCH_UNQUALIFIED_NOT_Q4",
        availability_assumption="EVENT_TIME_EQUALS_LOCAL_AVAILABILITY_FOR_REPLAY_ONLY",
        research_quote_window=dict(
            schema_version="arch008-live-quote-window/1",
            is_trade_bar=False,
            requested_cutoff=iso(cutoff),
            instrument=P["instrument"],
            trading_date=phase["day"],
            session=session,
            records=records,
            execution_authority=False,
        ),
    )
    return s, seen


def evaluate_phase(phase, quotes, delay):
    snap, seen = snapshot(phase, quotes, delay)
    result = REGISTRY.assess(CONTRACT.binding, snap)
    records = snap["research_quote_window"]["records"]
    cutoff = phase["start_ns"] + delay * NS
    times = [datetime.fromisoformat(r["event_time"]) for r in records]
    latest_age = (datetime.fromisoformat(snap["snapshot_at"]) - times[-1]).total_seconds() if times else None
    buckets = [datetime.fromisoformat(r["sample_minute"]) for r in records]
    consecutive = len(buckets) >= 2 and buckets[-1] - buckets[-2] == timedelta(minutes=1)
    return dict(
        day=phase["day"],
        phase_open_shanghai=phase["open_shanghai"],
        delay_seconds=delay,
        phase_start_utc=iso(phase["start_ns"]),
        cutoff_utc=iso(cutoff),
        eligible_observations_at_or_before_cutoff=seen,
        bucket_count=len(records),
        latest_two_consecutive=consecutive,
        latest_event_age_seconds=latest_age,
        latest_event_age_le30_only=latest_age is not None and 0 <= latest_age <= 30,
        adapter_strategy_data_status=result["status"],
        adapter_gaps=result["gaps"],
        records_sha256=digest(records),
        constructed_snapshot_sha256=digest(snap),
        execution_authority=False,
    ), snap


def audit():
    ticks = ROOT / "lh2701-backtest-ticks.csv"
    minutes = ROOT / "lh2701-serial-1m.csv"
    days, _ = load(minutes, json.loads(MINUTE_PROTOCOL.read_text()))
    phases = []
    for day, groups in days.items():
        if not "2026-11-12" <= day <= "2026-12-01":
            continue
        for group in groups:
            phases.append(
                dict(
                    day=day,
                    start_ns=stamp(group[0].start),
                    end_ns=stamp(group[-1].start + timedelta(minutes=1)),
                    open_shanghai=group[0].start.strftime("%H:%M"),
                )
            )
    assert len(phases) == 42 and len({p["day"] for p in phases}) == 14
    quotes, stats = read_quotes(ticks)
    rows = []
    snapshots = []
    for phase in phases:
        # Separate exact-phase source filter precedes every cutoff; never prior-phase buckets.
        source = [q for q in quotes if phase["start_ns"] <= q[0] < phase["end_ns"]]
        for delay in P["cutoff_seconds"]:
            row, snap = evaluate_phase(phase, source, delay)
            rows.append(row)
            snapshots.append(snap)
    aggregates = {}
    for delay in P["cutoff_seconds"]:
        selected = [r for r in rows if r["delay_seconds"] == delay]
        perphase = {}
        for opening in ("09:00", "10:30", "13:30"):
            subset = [r for r in selected if r["phase_open_shanghai"] == opening]
            perphase[opening] = dict(
                openings=len(subset),
                data_sufficient=sum(r["adapter_strategy_data_status"] == "DATA_SUFFICIENT" for r in subset),
                latest_freshness_le30=sum(r["latest_event_age_le30_only"] for r in subset),
                status_counts=dict(Counter(r["adapter_strategy_data_status"] for r in subset)),
            )
        aggregates[str(delay)] = dict(
            openings=len(selected),
            data_sufficient=sum(r["adapter_strategy_data_status"] == "DATA_SUFFICIENT" for r in selected),
            latest_freshness_le30=sum(r["latest_event_age_le30_only"] for r in selected),
            per_phase=perphase,
            failures=[r for r in selected if r["adapter_strategy_data_status"] != "DATA_SUFFICIENT"],
        )
    return dict(
        protocol_sha256=hashlib.sha256((HERE / "protocol.json").read_bytes()).hexdigest(),
        instrument=P["instrument"],
        days=14,
        phase_openings=42,
        assigned_model="GPT-6.1 Sol",
        assigned_reasoning_effort="medium",
        actual_model="NOT_EXPOSED",
        actual_reasoning_effort="NOT_EXPOSED",
        source_sha256={
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (ticks, minutes, POLICY_SOURCE, Path(predicates.__file__))
        },
        source_stats=stats,
        active_requirement=dict(field="quotes", duration_seconds=60, min_samples=2, max_age_seconds=90),
        quote_window_boundary_mode=REGISTRY.quote_window_boundary_mode,
        aggregates=aggregates,
        rows=rows,
        constructed_snapshots=snapshots,
        execution_authority=False,
        real_Q4_proven=False,
        model_calls=0,
        production_simulation_calls=0,
        limitations=[
            "Historicaleventtime substitutesforlocalavailability;earlywarm-up positive cannotproveactualreceipt/publicationlatency.",
            "ConstructedRAM-format sourcetagisrequiredbyactualpredicate,notgenuinequalifiedRAM provenance orQ4claim.",
            "LHonly,42observedphases,notI2701ormissingdatesgeneralization;missingdynamicbands/markethealth/ownergates.",
            "90secondwaitdoesnotensuredataifmissing/stalequotes;no freshnessthresholdrelaxation orpriorphase reuse.",
            "Readinessonly,nodirection/expectedreturn/PnL/orderclaim.",
        ],
    )


if __name__ == "__main__":
    full = audit()
    raw = json.dumps(full, indent=2, default=str) + "\n"
    local = ROOT / "lh-opening-readiness-full.json"
    local.write_text(raw)
    compact = {k: v for k, v in full.items() if k not in ("constructed_snapshots", "rows", "aggregates")}
    compact["rows"] = [
        dict(
            day=r["day"],
            phase=r["phase_open_shanghai"],
            delay_seconds=r["delay_seconds"],
            observations=r["eligible_observations_at_or_before_cutoff"],
            buckets=r["bucket_count"],
            latest_two_consecutive=r["latest_two_consecutive"],
            latest_age_seconds=r["latest_event_age_seconds"],
            freshness_le30_only=r["latest_event_age_le30_only"],
            strategy_data_status=r["adapter_strategy_data_status"],
            gaps=r["adapter_gaps"],
        )
        for r in full["rows"]
    ]
    compact["aggregates"] = {k: {n: v for n, v in a.items() if n != "failures"} for k, a in full["aggregates"].items()}
    compact["all_opening_details_sha256"] = digest(full["rows"])
    compact["constructed_snapshots_sha256"] = digest(full["constructed_snapshots"])
    compact["local_only_full_result"] = dict(path=str(local), sha256=hashlib.sha256(raw.encode()).hexdigest())
    compact["reproduction"] = [
        ".venv/bin/python evidence/arch-008/2026-12-01/opening-readiness/replay.py",
        ".venv/bin/python -m pytest -q evidence/arch-008/2026-12-01/opening-readiness/test_replay.py",
    ]
    (HERE / "result.json").write_text(json.dumps(compact, indent=2, default=str) + "\n")
    for k, v in full["aggregates"].items():
        print(k, {n: x for n, x in v.items() if n != "failures"})
