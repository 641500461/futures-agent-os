"""Read-only feasibility check on 5 previously isolated, non-authoritative proposals.

Case annotations below are manually transcribed from the frozen model proposals.
This is neither a strategy backtest nor authority to synthesize orders.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal as D
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.strategy_data_requirements import DataRequirement, _quote_suffix_facts

BASE = Path(".runtime/arch008-20261215-bar-recovery/format_only")
TZ = ZoneInfo("Asia/Shanghai")
dt = datetime.fromisoformat


@dataclass(frozen=True)
class Case:
    market: str
    long: bool
    entry_low: int
    entry_high: int
    spread_cap_ticks: int
    max_loss: str
    prior_bid_range: tuple[int, int] | None = None
    confirmation_bid: tuple[int, int] | None = None
    abort_bid_at_or_below: int | None = None
    abort_ask_at_or_above: int | None = None


CASES = {
    "05a5fa82-8e0a-5bf7-99df-3ba40dc0390b": Case("DCE.PP2701", False, 8949, 8950, 2, "32"),
    "50c5e4d7-ffdb-58dc-9201-458ff4036511": Case("DCE.Y2705", False, 8218, 8219, 1, "45", (8220, 8220), (8218, 8219)),
    "8b03c7bf-7c92-5694-bff3-a26399393aa0": Case("DCE.PP2701", True, 9210, 9220, 1, "82", abort_bid_at_or_below=9205),
    "8cbed20e-36bc-509e-b94b-f2711470df70": Case(
        "DCE.PP2701", False, 8939, 8940, 1, "22", (8940, 8940), (8939, 8939), abort_ask_at_or_above=8942
    ),
    "edf65908-321a-52f8-9948-22d17133d6c4": Case(
        "SHFE.FU2701", True, 3573, 3573, 1, "51.7865", (3570, 3571), (3572, 3572), abort_bid_at_or_below=3569
    ),
}


def conditions(row, case, tick):
    bid, ask, bs, az = (D(row[k]) for k in ("bid_price", "ask_price", "bid_size", "ask_size"))
    assert tick > 0 and 0 < bid <= ask and min(bs, az) >= 0
    price = ask if case.long else bid
    in_band = case.entry_low <= price <= case.entry_high
    bias = (bs - az) / (bs + az) if bs + az else D(0)
    depth = bias >= D(".2") if case.long else bias <= D("-.2")
    width = (ask - bid) / tick
    width_ok = width == 1 if case.spread_cap_ticks == 1 else width <= case.spread_cap_ticks
    confirmed = case.confirmation_bid is None or case.confirmation_bid[0] <= bid <= case.confirmation_bid[1]
    prior = case.prior_bid_range is not None and case.prior_bid_range[0] <= bid <= case.prior_bid_range[1]
    abort = (case.abort_bid_at_or_below is not None and bid <= case.abort_bid_at_or_below) or (
        case.abort_ask_at_or_above is not None and ask >= case.abort_ask_at_or_above
    )
    return in_band, depth and width_ok and confirmed and min(bs, az) > 0, prior, abort


def summarize_run(c, uid, case):
    review = json.loads((BASE / f"{uid}.review.json").read_text())
    trace = review["traces"]["strategy"]
    assert trace["input"]["parent_run_id"] == uid and trace["output"]["decision"] == "CANDIDATE"
    intent = trace["output"]["strategy_intent"]
    assert intent["max_loss"] == case.max_loss
    assert review["traces"]["pre_trade_critic"]["output"]["critic_verdict"] == "DEFER"
    snap = c.execute(
        text("select content from agent_shadow.artifact where kind='SNAPSHOT' and run_id=:run"), {"run": uid}
    ).scalar_one()
    assert snap["instrument"] == case.market and snap["decision_scope"] == "main-lh-i-simulation"
    snap_view = trace["input"]["snapshot"]
    assert snap_view["instrument"] == case.market and snap_view["snapshot_at"] == snap["snapshot_at"]
    start = dt(snap["snapshot_at"])
    end = min(start + timedelta(minutes=5), dt(snap["phase_end"]), dt(trace["input"]["expires_at"]))
    tick = D(snap_view["simulation_economics"]["tick_size"])
    assert tick == D(
        snap["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"]
    )
    observations = {}
    for (other,) in c.execute(
        text("""
       select content from agent_shadow.artifact where kind='SNAPSHOT'
       and content->>'instrument'=:instrument and content->>'decision_scope'=:scope
       and recorded_at>=:start and recorded_at<:ceiling
       order by recorded_at
    """),
        dict(
            instrument=case.market,
            scope=snap["decision_scope"],
            start=start,
            ceiling=dt(snap["phase_end"]) + timedelta(minutes=2),
        ),
    ):
        if any(other.get(k) != snap[k] for k in ("session", "trading_date", "phase_start", "phase_end", "account_id")):
            continue
        for row in other.get("research_quote_window", {}).get("records", []):
            event, available, observed = (dt(row[k]) for k in ("event_time", "available_time", "as_of"))
            if not start < event <= observed < end or not start < available <= observed:
                continue
            valid = _quote_suffix_facts(other, DataRequirement("quotes", 60, 1, 90), [row])
            if not valid:
                continue
            key = row["observation_sha256"]
            if key in observations:
                assert observations[key] == row
            observations[key] = row
    ordered = sorted(observations.values(), key=lambda r: (dt(r["as_of"]), dt(r["event_time"])))
    budget = c.execute(
        text("select content->'graph_budget' from agent_shadow.artifact where kind='OPPORTUNITY_SCAN' and run_id=:run"),
        {"run": uid},
    ).scalar_one()
    assert budget["mode"] == "BOUNDED_170_WITH_SYNTHESIS_RESERVE"
    durations = {role: entry["provider_receipt"]["latencyMs"] for role, entry in review["traces"].items()}
    assert set(durations) == {"strategy", "pre_trade_critic", "main_synthesize"}
    pair_ms = durations["strategy"] + durations["pre_trade_critic"]
    residual = budget["specialist_wall_seconds"] * 1000 - pair_ms
    assert all(isinstance(x, int) and x > 0 for x in durations.values())
    current = snap["quote_records"][0]
    initial = conditions(current, case, tick)
    assert dt(current["event_time"]) <= dt(current["as_of"]) <= start
    by_delay = {}
    for name, ms in {
        "strategy_critic_only": pair_ms,
        "observed_stopped_path": sum(durations.values()),
        "scenario_120s": 120000,
        "scenario_180s": 180000,
        "scenario_240s": 240000,
    }.items():
        delayed = [
            row
            for row in ordered
            if dt(row["event_time"]) > start + timedelta(milliseconds=ms)
            and dt(row["available_time"]) > start + timedelta(milliseconds=ms)
        ]
        flags = [conditions(row, case, tick) for row in delayed]
        by_delay[name] = dict(
            delay_ms=ms,
            samples=len(delayed),
            in_band=sum(q[0] for q in flags),
            in_band_and_book=sum(q[0] and q[1] for q in flags),
        )
    seen_prior = False
    abort = False
    # A fresh sequence in the primary result begins strictly after the
    # decision. Also check the more permissive initial-observation convention.
    start_prior, start_abort = initial[2:4]
    counts = dict(
        observed_samples=len(ordered),
        price_in_proposed_band=0,
        price_and_contemporaneous_book=0,
        all_sampled_prerequisites=0,
        with_snapshot_as_possible_prior_or_abort=0,
    )
    for row in ordered:
        in_band, book, prior, stop = conditions(row, case, tick)
        abort = abort or stop
        start_abort = start_abort or stop
        counts["price_in_proposed_band"] += in_band
        counts["price_and_contemporaneous_book"] += in_band and book
        if in_band and book and not abort and (case.prior_bid_range is None or seen_prior):
            counts["all_sampled_prerequisites"] += 1
        if in_band and book and not start_abort and (case.prior_bid_range is None or start_prior):
            counts["with_snapshot_as_possible_prior_or_abort"] += 1
        seen_prior = seen_prior or prior
        start_prior = start_prior or prior
    return dict(
        run_id=uid,
        instrument=case.market,
        as_of=start.astimezone(TZ).isoformat(),
        strategy_intent_sha256=hashlib.sha256(json.dumps(intent, sort_keys=True).encode()).hexdigest(),
        input_sha256=trace["input_sha256"],
        provider_ms=durations,
        max_remaining_specialist_budget_ms=residual,
        original_window_seconds=(end - start).total_seconds(),
        price_in_band_at_snapshot=initial[0],
        in_band_and_book_at_snapshot=initial[0] and initial[1],
        delayed_sample_counts=by_delay,
        requires_future_sequence=case.prior_bid_range is not None,
        requires_future_book_bias_and_spread=True,
        **counts,
    )


def main():
    engine = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
    )
    with engine.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        assert c.scalar(text("show transaction_read_only")) == "on"
        rows = [summarize_run(c, uid, case) for uid, case in CASES.items()]
    return dict(
        type="HISTORICAL_ANNOTATION_NO_EXECUTION",
        rows=rows,
        limitations=[
            "Only observed minute book samples during the original open five-minute interval within one phase are counted.",
            "Some intervals are missing; an observed match is not a fill, and a missing match is not proof of absence.",
            "Annotations are necessary conditions only. No continuous path, intraminute order, approval time or profit is assumed.",
            "Subsequent observations are excluded from every strategy and review request.",
            "Primary sequence counts use strictly post-snapshot samples. An alternative also allows the original book to count toward prior or abort conditions.",
            "Provider times are from isolated format-only replays. Stop-path synthesis is not a trade approval.",
            "90 s minus two sequential observed calls is an upper bound, excluding all orchestration cost. Remaining mandatory stages were never reached.",
            "Fixed 120/180/240 s delays are sensitivity scenarios, not actual time to submit a plan.",
        ],
    )


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
