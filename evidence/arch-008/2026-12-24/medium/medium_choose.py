"""Record a decision for one calendar year in isolation using only earlier completed years."""

from __future__ import annotations
import argparse
from medium_source import YEARS, PRODUCTS, HERE, publish, read, DAYS, LAST, require
from medium_book import Policy, select_year
from medium_data import load


def filename(y):
    return HERE / "choices" / f"{y}.json"


def frozen():
    answer = {p: {} for p in PRODUCTS}
    for y in YEARS[2:]:
        plan = read(filename(y))
        require(plan["year"] == y and plan["through"] == DAYS[LAST[y - 1]], "BAD_PICK")
        for p in PRODUCTS:
            selection = plan["products"][p]["selection"]
            answer[p][y] = Policy(p, *selection) if selection else None
    return answer


def pick(year, check=False):
    data = load(year - 1)
    result = select_year(data, year)
    publish(filename(year), result, check)
    print(
        "choices",
        year,
        result["through"],
        "products",
        len(result["products"]),
        "candidates",
        sum(len(z["tests"]) for z in result["products"].values()),
    )


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("year", type=int, choices=YEARS[2:])
    arg.add_argument("--check", action="store_true")
    args = arg.parse_args()
    pick(args.year, args.check)
