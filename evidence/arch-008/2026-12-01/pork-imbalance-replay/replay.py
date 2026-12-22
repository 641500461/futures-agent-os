"""Reconstruct frozen imbalance signals from available archived quotes and audit path coverage."""

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import argparse
import hashlib
import json

from futures_agent_os.learning_review.arch_learning import digest

OWNER = Path("src/futures_agent_os/accounting_settlement/persistent_simulation.py")
D = Decimal


@dataclass(frozen=True)
class Quote:
    event: datetime
    as_of: datetime
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal
    identity: str


def time(value):
    return datetime.fromisoformat(value)


def archive(rows):
    groups = defaultdict(dict)
    exclusions = Counter()
    for r in rows:
        if (r["snapshot_source"], r["quality"], r["expired"]) != (
            "qualified_ram_q4_bid_ask_quotes",
            "Q4_EXECUTION",
            "false",
        ):
            exclusions["expired_or_unqualified_snapshots"] += 1
            continue
        start, end, cutoff = (time(r[key]) for key in ("phase_start", "phase_end", "snapshot_at"))
        assert r["calendar_source_ref"].startswith("tqsdk:quote:observed")
        window = r["quote_window"] or {}
        if window:
            assert window["instrument"] == "DCE.LH2701" and window["trading_date"] == r["trading_date"]
            assert not window["is_trade_bar"] and not window["complete_tick_path"]
            assert time(window["requested_cutoff"]) == cutoff
        key = (r["trading_date"], start, end)
        for q in (r["quote_records"] or []) + (window.get("records") or []):
            event, available, received = (time(q[k]) for k in ("event_time", "available_time", "as_of"))
            bid, ask, bid_size, ask_size = (D(q[k]) for k in ("bid_price", "ask_price", "bid_size", "ask_size"))
            assert event <= received <= cutoff and available <= received
            assert q["source_ref"] == "tqsdk:quote:v1" and len(q["observation_sha256"]) == 64
            if (
                start <= event <= received < end
                and received - event <= timedelta(seconds=30)
                and (bid > 0 and ask >= bid and bid_size >= 0 and ask_size >= 0)
            ):
                ident = q["observation_sha256"]
                observation = Quote(event, received, bid, ask, bid_size, ask_size, ident)
                previous = groups[key].setdefault(ident, observation)
                assert previous == observation
            else:
                exclusions["quotes_outside_phase_or_invalid"] += 1
    return {
        key: sorted(qs.values(), key=lambda q: (q.as_of, q.event, q.identity)) for key, qs in groups.items()
    }, exclusions


def first_entry(quotes, clock, decision, direction, deadline):
    for quote in quotes[bisect_left(clock, decision) :]:
        if quote.as_of > deadline:
            return None
        size = quote.ask_size if direction == "LONG" else quote.bid_size
        if quote.event > decision and size >= 1:
            return quote
    return None


def first_sampled_crossing(quotes, clock, entry, direction, stop):
    for quote in quotes[bisect_right(clock, entry.as_of) :]:
        if quote.event <= entry.event:
            continue
        if direction == "LONG" and quote.bid <= stop and quote.bid_size >= 1:
            return quote
        if direction == "SHORT" and quote.ask >= stop and quote.ask_size >= 1:
            return quote
    return None


def candidates(quotes, start, end, *, max_age, expiry, imbalance_min, stop_step):
    """A missing minute resets persistence; emit only on the registered second observation."""
    clock = [q.as_of for q in quotes]
    prior_side, streak = None, 0
    minute = start.replace(second=0, microsecond=0)
    if minute < start:
        minute += timedelta(minutes=1)
    coverage = Counter()
    rows = []
    while minute < end:
        coverage["minutes"] += 1
        i = bisect_right(clock, minute) - 1
        quote = quotes[i] if i >= 0 else None
        direction = None
        if quote is not None and minute - quote.event <= max_age:
            coverage["observed"] += 1
            total = quote.bid_size + quote.ask_size
            imbalance = (quote.bid_size - quote.ask_size) / total if total else D(0)
            if abs(imbalance) >= imbalance_min:
                direction = "LONG" if imbalance > 0 else "SHORT"
            if direction is not None:
                coverage["imbalance_hits"] += 1
        streak = streak + 1 if direction and direction == prior_side else int(direction is not None)
        prior_side = direction
        if direction:
            anchor = quote.ask if direction == "LONG" else quote.bid
            stop = anchor - stop_step if direction == "LONG" else anchor + stop_step
            item = {
                "decision_at": minute.isoformat(),
                "direction": direction,
                "streak": streak,
                "arms": ["one_minute", "two_consecutive_minutes"] if streak == 2 else ["one_minute"],
                "imbalance": str(imbalance),
                "decision_bid": str(quote.bid),
                "decision_ask": str(quote.ask),
                "decision_quote_event": quote.event.isoformat(),
                "stop": str(stop),
                "first_preserved_entry_in_window": None,
                "first_preserved_stop_crossing_same_phase": None,
            }
            entry = first_entry(quotes, clock, minute, direction, minute + expiry)
            if entry is not None:
                item["first_preserved_entry_in_window"] = {
                    "as_of": entry.as_of.isoformat(),
                    "quote_event": entry.event.isoformat(),
                    "side_price": str(entry.ask if direction == "LONG" else entry.bid),
                    "opposite_quote_at_or_past_stop": entry.bid <= stop if direction == "LONG" else entry.ask >= stop,
                }
                cross = first_sampled_crossing(quotes, clock, entry, direction, stop)
                if cross is not None:
                    item["first_preserved_stop_crossing_same_phase"] = {
                        "as_of": cross.as_of.isoformat(),
                        "quote_event": cross.event.isoformat(),
                        "side_price": str(cross.bid if direction == "LONG" else cross.ask),
                    }
            rows.append(item)
        minute += timedelta(minutes=1)
    return coverage, rows


def run(data):
    freeze = data["freeze"]
    assert digest({k: v for k, v in freeze.items() if k != "freeze_sha256"}) == freeze["freeze_sha256"]
    assert freeze["contract"] == "lh-i-persistence-followup/v1" and freeze["instrument"] == "DCE.LH2701"
    owner_hash = hashlib.sha256(OWNER.read_bytes()).hexdigest()
    assert owner_hash == freeze["source_manifest"]["owner_and_research_code"][str(OWNER)]
    policy = freeze["hypothesis"]["owner_rule_parameters"]
    assert policy["stop_ticks"] == 2 and policy["time_exit"] is None and policy["take_profit"] is None
    assert policy["max_snapshot_age_seconds"] == policy["entry_expiry_seconds"] == 30
    assert ">=0.20" in freeze["hypothesis"]["statement"]
    tick_sizes = {D(r["governed_rule"]["parameters"]["tick_size"]) for r in data["runs"] if r["governed_rule"]}
    assert tick_sizes == {D("5")}
    groups, excluded = archive(data["runs"])
    all_hits, phases = [], []
    for (day, start, end), quotes in sorted(groups.items()):
        assert start > time(freeze["frozen_at"])
        coverage, hits = candidates(
            quotes,
            start,
            end,
            max_age=timedelta(seconds=policy["max_snapshot_age_seconds"]),
            expiry=timedelta(seconds=policy["entry_expiry_seconds"]),
            imbalance_min=D(".20"),
            stop_step=next(iter(tick_sizes)) * policy["stop_ticks"],
        )
        phases.append(
            {
                "trading_date": day,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "preserved_quotes": len(quotes),
                **coverage,
            }
        )
        all_hits.extend(hits)
    counts = {}
    for arm in ("one_minute", "two_consecutive_minutes"):
        counts[arm] = {}
        for direction in ("LONG", "SHORT"):
            subset = [h for h in all_hits if arm in h["arms"] and h["direction"] == direction]
            entries = [h for h in subset if h["first_preserved_entry_in_window"]]
            counts[arm][direction] = {
                "observable_signals": len(subset),
                "with_preserved_entry_quote": len(entries),
                "opposite_quote_at_or_past_stop_on_preserved_entry": sum(
                    h["first_preserved_entry_in_window"]["opposite_quote_at_or_past_stop"] for h in entries
                ),
                "with_later_sampled_stop_crossing_same_phase": sum(
                    h["first_preserved_stop_crossing_same_phase"] is not None for h in entries
                ),
            }
    return {
        "status": "OBSERVED_CANDIDATE_AND_PATH_COVERAGE_ONLY",
        "frozen_at": freeze["frozen_at"],
        "freeze_sha256": freeze["freeze_sha256"],
        "cutoff": data["as_of"],
        "owner_sha256": owner_hash,
        "frozen_rules": {
            "interval_seconds": 60,
            "imbalance_min": ".20",
            "expiry_seconds": 30,
            "stop_ticks": 2,
            "tick_size": "5",
            "time_exit": None,
            "take_profit": None,
            "fee_rate_base_per_side": ".00020",
            "fee_stress_multiplier": 2,
        },
        "runs": len(data["runs"]),
        "exclusions": dict(excluded),
        "coverage": {
            "observed_phases": len(phases),
            "dates_with_preserved_source_phase": len({p["trading_date"] for p in phases}),
            "total_minute_boundaries_in_observed_phases": sum(p["minutes"] for p in phases),
            "observed_eligible_minute_boundaries": sum(p.get("observed", 0) for p in phases),
            "unique_preserved_quotes_in_observed_phases": sum(p["preserved_quotes"] for p in phases),
            "complete_continuous_paths_proven": 0,
            "registered_days_minimum": 20,
        },
        "by_arm": counts,
        "phases": phases,
        "candidates": all_hits,
        "limits": [
            "Use latest preserved quote available by each exact source minute boundary, event age at most 30s. Unobserved quotes may change the true decision.",
            "Entry/crossing are first preserved examples; missing quotes may precede them. No accepted order, fill, position sequencing, profit or expectancy is inferred.",
            "Same-phase stop witnesses use frozen owner exit side: bid for a long, ask for a short. No stop witness does not establish survival.",
            "Coverage denominator includes only source phases found in archive; dates with samples are not proven complete trading dates.",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.input.read_bytes()
    answer = run(json.loads(raw))
    answer["input_sha256"] = hashlib.sha256(raw).hexdigest()
    args.output.write_text(json.dumps(answer, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: answer[k] for k in ("coverage", "by_arm", "exclusions")}, ensure_ascii=False, indent=2))
