"""Verify the existing in-window native bar spot checks without reconnecting to the provider."""

from collections import Counter
from pathlib import Path
import argparse

from riskbase import HERE, NAMES, read, require, src

DATES = {
    "known": (
        "2021-02-24",
        "2022-10-10",
        "2023-05-18",
        "2024-04-08",
        "2025-04-25",
        "2026-04-10",
        "2026-12-17",
    )
}


def summarize(group, daily):
    require(sorted(daily) == list(DATES[group]), "MISSING_SAMPLES")
    total = Counter()
    for rows in daily.values():
        require(set(rows) == set(NAMES), "MISSING_PRODUCTS")
        for details in rows.values():
            require(
                details["products"] == details["day_count"] == details["day_week_checks"] == 1
                and details["m5_count"] * 5 == details["m15_count"] * 15 == details["minutes"] > 0,
                "CHECK_COUNTS",
            )
            for unit in ("m5", "m15", "day"):
                require(all(details.get(f"{unit}_{field}") == 0 for field in ("prices", "oi", "volume")), "CHECK_BAR")
            require(not any(v for k, v in details.items() if k.endswith("_mismatch")), "CHECK_SIGNAL")
            total.update(details)
    require(min(total[k] for k in ("brackets", "features", "fills")) > 0, "NO_SOURCE_CHECKS")
    return dict(total)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    archive = read(parser.parse_args().source)["items"]
    data = {stamp: archive[stamp] for stamp in DATES["known"]}
    counts = summarize("known", data)
    src.save(HERE / "known.sample.json", dict(items=data, total=counts))
    print(counts)
