"""Event-time trigger/expiry witnesses for the unchanged 39 holdout watches.

Historical source ticks do not prove original local receipt, review completion at
an earlier tick, fills or returns. No provider/database/model calls occur here.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
import csv
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("holdout_generation_audit", HERE / "audit.py")
generation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generation)
ROOT = generation.ROOT
SOURCES = [
    ROOT / ".runtime/main-postrelease-20261207" / n for n in ("lh2701-backtest-ticks.csv", "lh-open-source-quotes.csv")
]
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def ns(value):
    delta = datetime.fromisoformat(value).astimezone(UTC) - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000


def iso(value):
    return (EPOCH + timedelta(microseconds=value // 1000)).isoformat()


def load_sources():
    streams, metadata = [], []
    for path in SOURCES:
        rows = []
        with path.open() as handle:
            for raw in csv.DictReader(handle):
                at, tick_id = int(raw["datetime"]), D(raw["id"])
                assert tick_id.is_finite() and tick_id == tick_id.to_integral_value()
                prices = [D(raw[k]) for k in ("bid_price1", "ask_price1", "bid_volume1", "ask_volume1")]
                bid, ask, bid_size, ask_size = prices
                valid = all(v.is_finite() for v in prices) and 0 < bid <= ask and min(bid_size, ask_size) >= 1
                rows.append(dict(at=at, id=int(tick_id), valid=valid, bid=bid, ask=ask))
        assert all(a["at"] <= b["at"] and a["id"] < b["id"] for a, b in zip(rows, rows[1:])), "SOURCE_NOT_ORDERED"
        streams.append(rows)
        metadata.append(
            dict(
                path=str(path.relative_to(ROOT)),
                sha256=generation.sha(path),
                rows=len(rows),
                first_event_at=iso(rows[0]["at"]),
                last_event_at=iso(rows[-1]["at"]),
                invalid_rows=sum(not r["valid"] for r in rows),
                id_discontinuities=sum(b["id"] != a["id"] + 1 for a, b in zip(rows, rows[1:])),
            )
        )
    # Never bridge the missing date/weekend by joining provider handles.
    return streams, metadata


def select_stream(streams, cutoff, phase_start, phase_end):
    candidates = [
        s
        for s in streams
        if s[0]["at"] <= cutoff <= s[-1]["at"] and any(phase_start <= r["at"] < phase_end for r in (s[0], s[-1]))
    ]
    # The three-day stream may have neither endpoint in an interior session.
    if not candidates:
        candidates = [s for s in streams if s[0]["at"] <= cutoff <= s[-1]["at"]]
    assert len(candidates) <= 1, "OVERLAPPING_SOURCE_HANDLES"
    return candidates[0] if candidates else None


def terminal(setup, quote):
    """Priority and comparisons copied exactly from frozen trigger_witnesses."""
    long = setup["direction"] == "LONG"
    stop, trigger, limit = (D(setup[k]) for k in ("stop", "trigger", "maximum_entry_price"))
    spread = D(setup["observed_ask"]) - D(setup["observed_bid"])
    bid, ask = quote["bid"], quote["ask"]
    invalid = (
        "OBSERVED_STOP_BEFORE_TRIGGER"
        if (bid <= stop if long else ask >= stop)
        else "OBSERVED_SPREAD_WIDENING"
        if ask - bid > spread
        else None
    )
    crossed = bid >= trigger if long else ask <= trigger
    if crossed and (ask > limit if long else bid < limit):
        invalid = "OBSERVED_GAP_BEYOND_ENTRY_LIMIT"
    return invalid or ("OBSERVED_TRIGGER_WITHIN_ENTRY_LIMIT" if crossed else None)


def evaluate(stream, setup, snapshot, horizon):
    cutoff = ns(snapshot["snapshot_at"])
    phase_start, phase_end = ns(snapshot["phase_start"]), ns(snapshot["phase_end"])
    end = min(horizon, ns(setup["expires_at"]))
    assert cutoff <= end <= phase_end
    if stream is None:
        return dict(status="INCONCLUSIVE", reason=["NO_SOURCE_HANDLE_COVERING_SNAPSHOT"], coverage_complete=False)
    times = [r["at"] for r in stream]
    first = bisect_right(times, cutoff)
    anchor = stream[first - 1] if first else None
    gap = not anchor or anchor["at"] < phase_start or not anchor["valid"]
    issues = ["MISSING_VALID_SAME_PHASE_LEFT_ANCHOR"] if gap else []
    last = anchor
    examined = 0
    for quote in stream[first : bisect_right(times, end)]:
        examined += 1
        if last is not None and quote["id"] != last["id"] + 1:
            issues.append("SOURCE_ID_DISCONTINUITY")
        last = quote
        if not quote["valid"]:
            issues.append("INVALID_QUOTE_IN_PATH")
            continue
        if quote["bid"] % D(
            snapshot["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"]
        ) or quote["ask"] % D(
            snapshot["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"]
        ):
            issues.append("NON_TICK_QUOTE_IN_PATH")
            continue
        event = terminal(setup, quote)
        if event:
            return dict(
                status="INCONCLUSIVE" if issues else event,
                coverage_complete=not issues,
                reason=sorted(set(issues)),
                observed_event=event,
                event_at=iso(quote["at"]),
                event_ns=quote["at"],
                tick_id=quote["id"],
                bid=str(quote["bid"]),
                ask=str(quote["ask"]),
                observations_examined=examined,
            )
    # An ID-adjacent right sentinel brackets absence of events through the horizon.
    right_index = bisect_left(times, end)
    right = stream[right_index] if right_index < len(stream) else None
    if right is None or right["at"] > phase_end:
        issues.append("NO_RIGHT_BOUNDARY_COVERAGE")
    elif right["at"] > end and last is not None and right["id"] != last["id"] + 1:
        issues.append("SOURCE_ID_DISCONTINUITY_AT_RIGHT_BOUNDARY")
    if right is not None and right["at"] > end and not right["valid"]:
        issues.append("INVALID_RIGHT_BOUNDARY_QUOTE")
    return dict(
        status="INCONCLUSIVE" if issues else "NO_TERMINAL_THROUGH_HORIZON",
        coverage_complete=not issues,
        reason=sorted(set(issues)),
        observations_examined=examined,
        horizon=iso(end),
        right_boundary_at=iso(right["at"]) if right else None,
    )


def audit(frozen, streams, metadata):
    setups = generation.audit(frozen)
    assert setups["summary"]["setup_status_counts"]["CONDITIONAL_WATCH"] == 39
    originals = {r["run_id"]: r for r in frozen["runs"]}
    rows = []
    for row in setups["rows"]:
        run = originals[row["run_id"]]
        snapshot = run["snapshot"]
        for setup in row["setups"]:
            if setup["status"] != "CONDITIONAL_WATCH":
                continue
            cutoff, finish, expiry = ns(snapshot["snapshot_at"]), ns(run["updated_at"]), ns(setup["expires_at"])
            assert finish >= cutoff and run["run_status"] in ("DEFERRED", "COMPLETED", "FAILED")
            stream = select_stream(streams, cutoff, ns(snapshot["phase_start"]), ns(snapshot["phase_end"]))
            original = evaluate(stream, setup, snapshot, expiry)
            until_finish = evaluate(stream, setup, snapshot, min(finish, expiry))
            if until_finish["status"] == "INCONCLUSIVE":
                delayed = "INCONCLUSIVE_PATH_BEFORE_WORKFLOW_FINISH"
            elif until_finish["status"] == "OBSERVED_TRIGGER_WITHIN_ENTRY_LIMIT":
                delayed = "TRIGGER_AT_OR_BEFORE_WORKFLOW_FINISH"
            elif until_finish["status"] != "NO_TERMINAL_THROUGH_HORIZON":
                delayed = "INVALIDATED_AT_OR_BEFORE_WORKFLOW_FINISH"
            elif finish >= expiry:
                delayed = "WORKFLOW_FINISHED_AT_OR_AFTER_EXPIRY"
            else:
                delayed = "AWAITING_AT_WORKFLOW_FINISH"
            rows.append(
                dict(
                    run_id=row["run_id"],
                    direction=setup["direction"],
                    snapshot_at=snapshot["snapshot_at"],
                    workflow_terminal_updated_at=run["updated_at"],
                    expires_at=setup["expires_at"],
                    workflow_delay_seconds=str(D(finish - cutoff) / D(1_000_000_000)),
                    setup=setup,
                    original_snapshot_clock=original,
                    original_invalidations_through_workflow_finish=until_finish,
                    workflow_finished_feasibility=delayed,
                    after_finish_outcome=(original["status"] if delayed == "AWAITING_AT_WORKFLOW_FINISH" else None),
                    candidate_ready=False,
                    execution_authority=False,
                )
            )
    return dict(
        schema="arch008.structural-holdout-event-path/1",
        rule="structural-range-reversal/1",
        input_sha256=generation.sha(generation.PRIVATE),
        rule_sha256=generation.sha(generation.ORIGINAL / "shortlist.py"),
        source_metadata=metadata,
        summary=dict(
            watches=len(rows),
            original_snapshot_clock=Counter(r["original_snapshot_clock"]["status"] for r in rows),
            workflow_finished_feasibility=Counter(r["workflow_finished_feasibility"] for r in rows),
            awaiting_after_finish_outcomes=Counter(
                r["after_finish_outcome"] for r in rows if r["after_finish_outcome"]
            ),
            original_inconclusive_reasons=Counter(
                v
                for r in rows
                if r["original_snapshot_clock"]["status"] == "INCONCLUSIVE"
                for v in r["original_snapshot_clock"]["reason"]
            ),
        ),
        rows=rows,
        provider_calls=0,
        production_writes=0,
        candidate_ready=False,
        execution_authority=False,
        semantics="Historical provider EVENT TIME ordered witnesses, not historical local availability or trades. "
        "Same frozen priority: stop, widening, then crossed trigger/gap override; five-minute expiry unchanged. "
        "Paths need same-phase left anchor, valid tick prices/depth and contiguous provider IDs; no terminal requires right sentinel. "
        "Missing or invalid paths remain inconclusive. No fills, holding-period returns, win rate or qualification. "
        "Workflow finish uses archived terminal workflow updated_at; snapshot-clock triggers are not retroactive orders.",
        assigned_model="gpt-6.1-sol",
        assigned_reasoning_effort="medium",
        actual_model="NOT_EXPOSED",
        actual_reasoning_effort="NOT_EXPOSED",
    )


def main():
    frozen = json.loads(generation.PRIVATE.read_text())
    streams, metadata = load_sources()
    result = audit(frozen, streams, metadata)
    result["script_sha256"] = generation.sha(Path(__file__))
    (HERE / "event-path-audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
