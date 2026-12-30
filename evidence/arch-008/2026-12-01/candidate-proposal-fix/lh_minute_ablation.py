"""Fixed-pattern sensitivity diagnostic. Never changes the installed risk rule."""

import argparse
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from lh_minute_replay import load, measures, replay, PROTOCOL


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("minutes", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    baseline = json.loads(PROTOCOL.read_text())
    days, excluded = load(args.minutes, baseline)
    dates = list(days)
    split = len(dates) // 2
    results = {}
    for name, cap, slip, spread, fees in (
        ("current_cap_and_cost", 1000, 1, 1, "0.00020"),
        ("unlimited_cap_same_cost", Decimal("Infinity"), 1, 1, "0.00020"),
        ("current_cap_no_cost", 1000, 0, 0, "0"),
        ("unlimited_cap_no_cost", Decimal("Infinity"), 0, 0, "0"),
    ):
        spec = {
            **baseline,
            "cost": {**baseline["cost"], "risk_cap_cny": cap, "open_rate": fees, "close_today_rate": fees},
        }
        results[name] = {}
        for phase, chosen in (("first", dates[:split]), ("later", dates[split:])):
            for family in baseline["families"]:
                trades, counts = replay({day: days[day] for day in chosen}, spec, family, slip, spread_ticks=spread)
                results[name][f"{family}/{phase}"] = {**measures(trades), "counts": counts}
    args.output.write_text(
        json.dumps(
            {
                "status": "RESEARCH_ONLY",
                "production_policy_changed": False,
                "protocol_sha256": sha256(PROTOCOL.read_bytes()).hexdigest(),
                "source_sha256": sha256(args.minutes.read_bytes()).hexdigest(),
                "trading_days": len(dates),
                "incomplete_days": excluded,
                "results": results,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
