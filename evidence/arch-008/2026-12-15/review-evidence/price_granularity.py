"""Exploratory sensitivity of fixed price evidence in old summaries.

No forward data. No plan, order, trigger, profitability test or candidate
label. Compare the distance to the earlier favorable *displayed* extreme under
ten compatible translations. A fixed common reference below all translated
prior highs (above all lows for the reverse case) is an illustrative convention,
not a strategy, mandatory threshold, target, forecast or execution claim.
"""

from decimal import Decimal as D
import json
from collections import defaultdict
from datetime import datetime
from sqlalchemy import text, create_engine
from old_requirements import ANNOTATIONS
from coverage_check import extract, malformed, PREVIOUS_END, _fee
from precision import simulation_price_zones


def geometry(zones, econ, side):
    tick, mult = D(econ["tick_size"]), D(econ["multiplier"])
    if (
        side not in (-1, 1)
        or tick <= 0
        or mult <= 0
        or zones.get("execution_authority") is not False
        or zones.get("status") != "DESCRIPTIVE_INTERVALS_ONLY"
    ):
        raise ValueError("INVALID_SCOPE")

    def band(name):
        lo, hi = map(D, zones[name])
        if lo <= tick or lo % tick or hi - lo != tick * 9:
            raise ValueError("INVALID_INTERVAL")
        return [lo + tick * i for i in range(10)]

    entry = band("current_ask_zone" if side == 1 else "current_bid_zone")
    opposite = band("prior_bid_high_zone" if side == 1 else "prior_ask_low_zone")
    fixed = min(opposite) if side == 1 else max(opposite)

    def diff(a, b, extra):
        aa = a + side * extra * tick
        bb = b - side * extra * tick
        return (
            (bb - aa) * side * mult - _fee(econ["fees"]["open"], aa, mult) - _fee(econ["fees"]["close_today"], bb, mult)
        )

    def covers(exits, extra):
        return all(diff(a, b, extra) > 0 for a, b in zip(entry, exits, strict=True))

    original = {int((b - a) * side / tick) for a, b in zip(entry, opposite, strict=True)}
    assert len(original) == 1
    aligned_distance = original.pop()
    fixed_distance = min(int((fixed - a) * side / tick) for a in entry)
    assert fixed_distance == aligned_distance - 9
    return dict(
        aligned_distance_ticks=aligned_distance,
        fixed_distance_ticks=fixed_distance,
        aligned_covers=covers(opposite, 0),
        fixed_covers=covers([fixed] * 10, 0),
        aligned_stress=covers(opposite, 1),
        fixed_stress=covers([fixed] * 10, 1),
    )


def analyze(records):
    cases = defaultdict(list)
    seen = set()
    for item in records:
        if not malformed(item):
            continue
        pid = str(item.run_id)[:8]
        a = ANNOTATIONS[pid]
        assert pid not in seen and item.symbol == a.instrument
        seen.add(pid)
        z = simulation_price_zones(item.snap)
        if z["status"] == "UNAVAILABLE":
            continue
        result = geometry(z, item.economics, a.side)
        cases["all"].append(result)
        cases["sequence" if a.sequence else "single_point"].append(result)
    assert seen == set(ANNOTATIONS)
    return dict(
        type="DESCRIPTIVE_FIXED_REFERENCE_SENSITIVITY",
        proposals=len(seen),
        population="Original invalid proposals with six or more valid observations and matching terminal quote",
        limits=[
            "Prior favorable displayed extreme excludes current sample. It is not an executable quote, required threshold, economic target, return distribution or evidence of persistence.",
            "Aligned marks retain the common translation between sides. Fixed marks compare a single reference within the favorable extreme for every possible translation.",
            "Coverage is a strict sign test of price distance minus opening and same-day closing charges under all ten translations, with extra one-tick adverse marks per side under stress.",
            "No strategy inference, calibration, live role input, raw data export, hold period, or future sample.",
        ],
        groups={
            k: dict(
                n=len(rs),
                nonpositive_distance=sum(r["aligned_distance_ticks"] <= 0 for r in rs),
                **{
                    field: sum(r[field] for r in rs)
                    for field in ("aligned_covers", "fixed_covers", "aligned_stress", "fixed_stress")
                },
            )
            for k, rs in cases.items()
        },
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
        data = extract(c, datetime.fromisoformat("2026-12-09T15:20:00+08:00"), datetime.fromisoformat(PREVIOUS_END))
    db.dispose()
    print(json.dumps(analyze(data), indent=2))
