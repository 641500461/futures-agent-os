"""Pure descriptive evidence for sampled books, never strategy or execution authority.

Fixed 60s / 2 / 90s matches the installed direct-quote data contract. The
three-observation reporting floor is only a disclosure/diagnostic floor; it
neither changes admission nor establishes statistically reliable persistence.
No repair, sorting, price-level output, sequence output, or time lookup occurs.
"""

from datetime import datetime
from math import ceil
from decimal import Decimal
from typing import Any

from futures_agent_os.agent_orchestration.arch_shadow import utc
from futures_agent_os.agent_orchestration.strategy_data_requirements import (
    DataRequirement,
    FRESH_PREVIOUS_PAIR_ON_ROLLOVER,
    _quote_facts,
    _quote_suffix_facts,
    _sufficient,
)

_PAIR = DataRequirement("quotes", 60, 2, 90)


def simulation_window_evidence(snapshot: Any) -> dict[str, Any]:
    """Summarize only a fully valid contiguous latest window; expose failures too.

    Previous-pair qualification is described independently and never substitutes
    for latest-window evidence. No account, sizing or plan facts are produced.
    """
    result: dict[str, Any] = dict(
        version="arch008-simulation-window-evidence/1",
        execution_authority=False,
        window_status="INVALID_OR_INCOMPLETE_WINDOW",
        latest_pair_status="UNQUALIFIED_LATEST",
        rollover_previous_pair_status="NOT_ESTABLISHED",
        persistence_status="NOT_ESTABLISHED",
        terminal_rollover_observed=False,
        sample_count=0,
        limitations=[
            "Minute book samples are not trades, OHLCV, tick paths, or fill evidence.",
            "Descriptive sample counts do not establish continuation or statistical reliability.",
            "Sampled adverse jumps omit intraminute extremes and cannot bound stop loss or guarantee execution.",
            "Side switches count adjacent unequal nonzero book sides; equal depths break continuity.",
            "One-lot depth coverage is displayed liquidity only, not executable fill availability.",
            "bid_larger/ask_larger mean strictly larger visible size, not the >=20% current_book_bias threshold.",
        ],
    )
    try:
        rows = snapshot.get("research_quote_window", {}).get("records", [])
        if not isinstance(rows, list):
            return result
        n = len(rows)
        result["sample_count"] = n
        if n < 3:
            result["persistence_status"] = "INSUFFICIENT_SAMPLES"
        if n:
            terminal_event = utc(datetime.fromisoformat(rows[-1]["event_time"]))
            terminal_minute = utc(datetime.fromisoformat(rows[-1]["sample_minute"]))
            result["terminal_rollover_observed"] = terminal_event < terminal_minute
        latest = _quote_suffix_facts(snapshot, _PAIR, rows)
        if _sufficient(latest, _PAIR, snapshot):
            result["latest_pair_status"] = "QUALIFIED_LATEST"
        else:
            previous = _quote_facts(snapshot, _PAIR, boundary_mode=FRESH_PREVIOUS_PAIR_ON_ROLLOVER)
            if _sufficient(previous, _PAIR, snapshot):
                result["rollover_previous_pair_status"] = "QUALIFIED_PREVIOUS_NOT_LATEST"
        if not n:
            return result
        # Validate every row, not just a good pair hiding an earlier bad row.
        requirement = DataRequirement("quotes", 60, n, 90)
        facts = _quote_suffix_facts(snapshot, requirement, rows)
        if not _sufficient(facts, requirement, snapshot):
            return result
        result["window_status"] = "INSUFFICIENT_SAMPLES" if n < 2 else "VALID_LATEST_WINDOW"
        cutoff = utc(datetime.fromisoformat(snapshot["snapshot_at"]))
        event = utc(datetime.fromisoformat(rows[-1]["event_time"]))
        result["latest_sample_age_seconds"] = ceil((cutoff - event).total_seconds())
        result["observed_minute_bucket_span_seconds"] = (n - 1) * 60
        if n < 3:
            return result
        if n > 16:
            result["persistence_status"] = "WINDOW_EXCEEDS_REPORTING_LIMIT"
            return result
        result["persistence_status"] = "DESCRIPTIVE_MULTI_SAMPLE_ONLY"
        tick = Decimal(
            snapshot["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"]
        )
        if not tick.is_finite() or tick <= 0:
            return result
        bids = [Decimal(r["bid_price"]) for r in rows]
        asks = [Decimal(r["ask_price"]) for r in rows]
        mids = [(b + a) / 2 for b, a in zip(bids, asks)]
        depths = [(Decimal(r["bid_size"]), Decimal(r["ask_size"])) for r in rows]
        sides = [(b > a) - (b < a) for b, a in depths]
        # Neutral observations break a run; no directional threshold is added.
        run = max_run = 0
        last = 0
        switches = 0
        for side in sides:
            if side and last and side != last:
                switches += 1
            run = run + 1 if side and side == last else int(bool(side))
            max_run = max(max_run, run)
            last = side
        result["statistics"] = dict(
            both_sides_one_lot_samples=sum(b >= 1 and a >= 1 for b, a in depths),
            bid_larger_samples=sides.count(1),
            ask_larger_samples=sides.count(-1),
            equal_depth_samples=sides.count(0),
            longest_same_nonzero_book_side_run=max_run,
            book_side_switch_count=switches,
            midpoint_up_intervals=sum(b > a for a, b in zip(mids, mids[1:])),
            midpoint_down_intervals=sum(b < a for a, b in zip(mids, mids[1:])),
            midpoint_flat_intervals=sum(b == a for a, b in zip(mids, mids[1:])),
            midpoint_range_ticks=str((max(mids) - min(mids)) / tick),
            midpoint_net_change_ticks=str((mids[-1] - mids[0]) / tick),
            max_spread_ticks=str(max(a - b for b, a in zip(bids, asks)) / tick),
            max_sampled_bid_down_ticks=str(max([Decimal(0)] + [a - b for a, b in zip(bids, bids[1:])]) / tick),
            max_sampled_ask_up_ticks=str(max([Decimal(0)] + [b - a for a, b in zip(asks, asks[1:])]) / tick),
        )
    except AttributeError, KeyError, TypeError, ValueError, ArithmeticError, IndexError:
        # No partial numeric statistics may survive a malformed snapshot.
        result.pop("statistics", None)
    return result
