"""Read only complete prior dates for one year of the rolling historical comparison."""

from __future__ import annotations
import argparse
from market_scope import HERE, PRODUCTS, publish, prior, require
from verify_five import load_slice
from specialized_eval import choose


def lock(year, check=False):
    stop = next(i for i, d in enumerate(prior.dates()[0]) if d[:4] == str(year))
    series = load_slice(0, stop)
    require(all(int(row["day"][:4]) < year for row in series), "EXPOSED_TARGET")
    payload = {p: choose(series, p, year) for p in PRODUCTS}
    publish(HERE / "selection" / f"{year}.json", payload, check)
    print(year, series[-1]["day"], sum(bool(v["choice"]) for v in payload.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("year", type=int, choices=prior.YEARS[2:])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    lock(args.year, args.check)
