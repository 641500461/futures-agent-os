"""Predeclared fixed-exit historical diagnostic; no API, DB, models or orders."""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from decimal import Decimal as D
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("exit_path", HERE / "path_audit.py")
path = importlib.util.module_from_spec(spec)
spec.loader.exec_module(path)
SECOND = 1_000_000_000


def quality(previous, quote, tick, strict=True):
    issues = []
    if not quote["valid"]:
        issues.append("INVALID_TOP_OF_BOOK")
    elif quote["bid"] % tick or quote["ask"] % tick:
        issues.append("OFF_TICK_TOP_OF_BOOK")
    if previous is not None:
        if quote["id"] != previous["id"] + 1:
            issues.append("SOURCE_ID_DISCONTINUITY")
        if strict and quote["at"] - previous["at"] > 5 * SECOND:
            issues.append("QUOTE_GAP_OVER_FIVE_SECONDS")
    return issues


def prefix_quality(stream, snapshot, end, tick, strict=True, end_id=None):
    if stream is None:
        return ["NO_SOURCE_HANDLE"]
    times = [q["at"] for q in stream]
    cutoff, start = path.ns(snapshot["snapshot_at"]), path.ns(snapshot["phase_start"])
    index = bisect_right(times, cutoff)
    anchor = stream[index - 1] if index else None
    if anchor is None or anchor["at"] < start or (strict and cutoff - anchor["at"] > 5 * SECOND):
        return ["MISSING_FRESH_SAME_SESSION_LEFT_ANCHOR"]
    issues = quality(None, anchor, tick, strict)
    previous = anchor
    for quote in stream[index : bisect_right(times, end)]:
        if end_id is not None and quote["id"] > end_id:
            break
        issues.extend(quality(previous, quote, tick, strict))
        previous = quote
    if strict and end - previous["at"] > 5 * SECOND:
        issues.append("QUOTE_GAP_OVER_FIVE_SECONDS")
    return sorted(set(issues))


def witnessed(stream, setup, snapshot, horizon, strict=True):
    result = path.evaluate(stream, setup, snapshot, horizon)
    tick = D(snapshot["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"])
    through = result.get("event_ns", min(horizon, path.ns(setup["expires_at"])))
    issues = prefix_quality(stream, snapshot, through, tick, strict, result.get("tick_id"))
    if issues:
        return dict(status="INCONCLUSIVE", reason=sorted(set(issues + result.get("reason", []))))
    return result


def payoff(params, entry, exit_price, direction):
    """Use exactly the frozen original fee/stress implementation (one tick/leg)."""
    return path.generation.original_module().net(params, entry, exit_price, direction)


def exit_path(stream, setup, snapshot, event, net=payoff, strict=True):
    params = snapshot["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]
    tick = D(params["tick_size"])
    entry_ns = event["event_ns"]
    if not path.ns(snapshot["phase_start"]) <= entry_ns < path.ns(snapshot["phase_end"]):
        return dict(status="NO_ENTRY", reason="ENTRY_OUTSIDE_EXCLUSIVE_CONTINUOUS_SESSION")
    long = setup["direction"] == "LONG"
    entry = D(event["ask"] if long else event["bid"])
    loss = -net(params, entry, D(setup["stop"]), setup["direction"])
    base = dict(entry_at=path.iso(entry_ns), displayed_entry=str(entry), stressed_initial_loss_cny=str(loss))
    if not 0 < loss <= D(setup["risk_cap_cny"]):
        return dict(base, status="INITIAL_STOP_RISK_REJECTED")
    issues = prefix_quality(stream, snapshot, entry_ns, tick, strict, event.get("tick_id"))
    if issues:
        return dict(base, status="UNRESOLVED", reasons=issues)
    phase_end = path.ns(snapshot["phase_end"])
    threshold = min(entry_ns + 600 * SECOND, phase_end)
    times = [q["at"] for q in stream]
    index = next(
        (i + 1 for i, q in enumerate(stream) if q["id"] == event.get("tick_id")), bisect_right(times, entry_ns)
    )
    previous = stream[index - 1]
    if not strict:
        three = stream[max(0, index - 3) : index]
        if (
            len(three) != 3
            or any(q["at"] < path.ns(snapshot["phase_start"]) for q in three)
            or any(b["at"] <= a["at"] or quality(a, b, tick, True) for a, b in zip(three, three[1:]))
            or quality(None, three[0], tick)
        ):
            return dict(
                base, status="UNRESOLVED", reasons=["TRIGGER_LACKS_THREE_VALID_ADJACENT_QUOTES_WITHIN_FIVE_SECONDS"]
            )
    for quote in stream[index:]:
        if quote["at"] >= phase_end:
            break
        issues = quality(previous, quote, tick, strict)
        if issues:
            return dict(base, status="UNRESOLVED", reasons=issues)
        previous = quote
        price = quote["bid"] if long else quote["ask"]
        reason = (
            "STOP"
            if (price <= D(setup["stop"]) if long else price >= D(setup["stop"]))
            else "TARGET"
            if (price >= D(setup["target"]) if long else price <= D(setup["target"]))
            else "TEN_MINUTE_TIME_EXIT"
            if quote["at"] >= threshold and threshold < phase_end
            else None
        )
        if reason:
            return dict(
                base,
                status="RESOLVED_HISTORICAL_PATH",
                exit_kind=reason,
                exit_at=path.iso(quote["at"]),
                displayed_exit=str(price),
                stressed_net_cny=str(net(params, entry, price, setup["direction"])),
            )
    if threshold == phase_end:
        right = bisect_left(times, phase_end)
        if (
            right < len(stream)
            and right
            and stream[right]["id"] == previous["id"] + 1
            and 0 < phase_end - previous["at"] <= 5 * SECOND
        ):
            price = previous["bid"] if long else previous["ask"]
            return dict(
                base,
                status="RESOLVED_RETROSPECTIVE_CLOSE_MARK",
                exit_kind="SESSION_CLOSE_RETROSPECTIVE_MARK",
                exit_at=path.iso(previous["at"]),
                displayed_exit=str(price),
                stressed_net_cny=str(net(params, entry, price, setup["direction"])),
            )
    return dict(base, status="UNRESOLVED", reasons=["MISSING_COMPLETE_PATH_THROUGH_TIME_OR_SESSION_END"])


def diagnostic(frozen, streams, metadata, strict=True):
    generated = path.generation.audit(frozen)
    originals = {r["run_id"]: r for r in frozen["runs"]}
    rows = []
    for row in generated["rows"]:
        run = originals[row["run_id"]]
        snapshot = run["snapshot"]
        cutoff = path.ns(snapshot["snapshot_at"])
        for setup in row["setups"]:
            if setup["status"] != "CONDITIONAL_WATCH":
                continue
            expiry = path.ns(setup["expires_at"])
            stream = path.select_stream(
                streams, cutoff, path.ns(snapshot["phase_start"]), path.ns(snapshot["phase_end"])
            )
            for arm, latency in [
                ("workflow_finished", path.ns(run["updated_at"])),
                ("snapshot_plus_180_seconds", cutoff + 180 * SECOND),
            ]:
                result = dict(run_id=row["run_id"], direction=setup["direction"], arm=arm, latency_at=path.iso(latency))
                prefix = witnessed(stream, setup, snapshot, min(latency, expiry), strict)
                if prefix["status"] == "INCONCLUSIVE":
                    result.update(status="UNRESOLVED", reasons=prefix["reason"])
                elif prefix["status"] != "NO_TERMINAL_THROUGH_HORIZON":
                    result.update(status="NO_ENTRY", reason=prefix["status"] + "_AT_OR_BEFORE_LATENCY")
                elif latency >= expiry:
                    result.update(status="NO_ENTRY", reason="ORIGINAL_FIVE_MINUTE_EXPIRY_REACHED")
                else:
                    event = witnessed(stream, setup, snapshot, expiry, strict)
                    if event["status"] == "OBSERVED_TRIGGER_WITHIN_ENTRY_LIMIT":
                        result.update(exit_path(stream, setup, snapshot, event, strict=strict))
                    elif event["status"] == "INCONCLUSIVE":
                        result.update(status="UNRESOLVED", reasons=event["reason"])
                    else:
                        result.update(status="NO_ENTRY", reason=event["status"])
                rows.append(result)
    return dict(
        schema="arch008.fixed-exit-diagnostic/1",
        path_coverage_assumption="STRICT_FULL_PATH_MAX_5_SECONDS"
        if strict
        else "SPARSE_CONTIGUOUS_ID_SENSITIVITY_WITH_LOCAL_TRIGGER_TRIPLE_NOT_Q4",
        summary={
            arm: dict(Counter(r["status"] for r in rows if r["arm"] == arm))
            for arm in ("workflow_finished", "snapshot_plus_180_seconds")
        },
        rows=rows,
        source_metadata=metadata,
        semantics="Separate overlapping historical paths, never portfolio or actual fills. One adverse tick per leg and original bound fees. Session-close exit is retrospective mark, not executable future order. Zero entries is no payoff evidence. No tuning, win-rate, expected profitability or strategy activation.",
        provider_calls=0,
        model_calls=0,
        production_writes=0,
        execution_authority=False,
        candidate_ready=False,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=path.generation.PRIVATE)
    parser.add_argument(
        "--source", type=Path, action="append", help="Exact non-overlapping frozen CSV handles; replaces default list"
    )
    parser.add_argument("--output", type=Path, default=HERE / "exit-result.json")
    args = parser.parse_args()
    assert args.output.parent.resolve() == HERE and args.output.name.startswith("exit-")
    frozen = json.loads(args.input.read_text())
    if args.source:
        path.SOURCES = [p.resolve() for p in args.source]
    streams, metadata = path.load_sources()
    result = diagnostic(frozen, streams, metadata)
    result["gap_sensitivity"] = diagnostic(frozen, streams, metadata, strict=False)
    result["protocol_sha256"] = path.generation.sha(HERE / "exit-protocol.json")
    result["input"] = dict(path=str(args.input), sha256=path.generation.sha(args.input))
    result["code_sha256"] = path.generation.sha(Path(__file__))
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(dict(primary=result["summary"], sensitivity=result["gap_sensitivity"]["summary"]), indent=2))


if __name__ == "__main__":
    main()
