"""Local diagnostic for price granularity. No floats, raw output, or model calls."""

from collections import Counter
from datetime import datetime as DT
from decimal import Decimal as D
import json

from sqlalchemy import create_engine, text
from coverage_check import extract, malformed, simulation_model_summary, PREVIOUS_END
from old_requirements import ANNOTATIONS, classify

from simulation_price_zones import simulation_price_zones


def overlap(tick, zone, lo, hi):
    first, last = map(D, zone)
    assert last - first == tick * 9
    return sum(lo <= first + i * tick <= hi for i in range(10))


def measure(records):
    counts = Counter()
    book = Counter()
    coverage = Counter()
    outcomes = Counter()
    check = Counter()
    cases = []
    for rec in records:
        s = rec.snap
        if not rec.status or not s:
            continue
        counts["strategy_requests"] += 1
        view = simulation_model_summary(s, full_snapshot_ref="diagnostic-only")
        assert view["local_market_summary"] == rec.summary
        assert view["simulation_economics"] == rec.economics
        assert not view["execution_authority"] and not view["review_facts"]["execution_authority"]
        assert not any(
            key in json.dumps(view)
            for key in (
                '"bid_price"',
                '"ask_price"',
                '"bid_size"',
                '"ask_size"',
                '"quote_basis"',
                '"average_price"',
                '"account_config"',
                '"event_time"',
                '"observation_sha256"',
            )
        )
        book[view["review_facts"]["owner_facts_status"]] += 1
        z = simulation_price_zones(s)
        coverage[z["status"]] += 1
        err = malformed(rec)
        if err:
            counts["format_errors"] += 1
        if z["status"] == "UNAVAILABLE":
            continue
        counts["measurable"] += 1
        assert not z["execution_authority"]
        q = s["quote_records"][0]
        tick = D(rec.economics["tick_size"])
        assert tick > 0
        for side, field in [("bid", "bid_price"), ("ask", "ask_price")]:
            levels = [D(r[field]) for r in s["research_quote_window"]["records"][:-1]]
            for pair, target in (
                (f"current_{side}_zone", D(q[field])),
                (f"prior_{side}_high_zone", max(levels)),
                (f"prior_{side}_low_zone", min(levels)),
            ):
                assert overlap(tick, z[pair], target, target) == 1
                check[pair] += 1
        if not err:
            continue
        a = ANNOTATIONS[str(rec.run_id)[:8]]
        possible = overlap(tick, z["current_ask_zone" if a.side == 1 else "current_bid_zone"], D(a.lo), D(a.hi))
        actual = classify(q, a, tick)[0]
        assert (possible > 0 or not actual) and (possible < 10 or actual)
        group = "ALL_IN_BAND" if possible == 10 else "NONE_IN_BAND" if possible == 0 else "PARTIAL"
        outcomes[group] += 1
        cases.append(
            dict(
                id=str(rec.run_id), n_possible_levels_in_proposed_band=possible, original_snapshot_price_in_band=actual
            )
        )
    return dict(
        type="ISOLATED_INPUT_PRECISION_ONLY",
        counts=dict(counts),
        new_owner_projection=dict(book),
        interval_availability=dict(coverage),
        checked_intervals=dict(check),
        format_error_regions=dict(outcomes),
        rows=cases,
        limits=[
            "A ten-point interval counts compatible price levels, not equally likely outcomes.",
            "Point-in-time hidden position relative to a proposed band ignores thesis conditions, future checks and execution.",
            "The interval prototype is diagnostic only. No additional field was supplied to a role or trading service.",
        ],
    )


if __name__ == "__main__":
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=45000"},
    )
    with db.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        assert c.scalar(text("SHOW transaction_read_only")) == "on"
        data = extract(c, DT.fromisoformat("2026-12-09T15:20:00+08:00"), DT.fromisoformat(PREVIOUS_END))
    db.dispose()
    print(json.dumps(measure(data), indent=2))
