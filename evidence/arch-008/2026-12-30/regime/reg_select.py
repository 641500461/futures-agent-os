"""Select solely from the first 16 frozen quarterly decision files."""

from __future__ import annotations
from collections import Counter
import argparse
from reg_rules import PLAN, HERE, TARGETS, FIRST, DAYS, read, require, publish, src
from reg_book import TRIAL, PREFIX, build, LAG, operate, view, stats
from next_select import screen
from reg_lots import execute, METHODS, LONGS

SEAL = HERE / "nominations.json"
require(
    PLAN["design"]["discovery"] == [2021, 2022, 2023]
    and PLAN["design"]["check"] == [2024]
    and PLAN["design"]["locked"] == [2025, 2026],
    "ORDER",
)


def early(t, code, first, last, how=None):
    w = view(t, [code])

    def book(c):
        if how:
            return execute(t, w, how, c, first, last=last)
        return operate(w, c, first, last=last, check=c in ("stress", "combined"))

    result = stats(book("stress"))
    result["delay"] = {c: sum(book(c).net) for c in LAG}
    return result


def select(t):
    table = {}
    counts = Counter()
    names = []
    for k in TRIAL:
        a = early(t, k, 2021, 2023)
        b = early(t, k, 2024, 2024)
        failed = screen(a, b)
        table[k] = dict(discovery=a, check=b, failed=failed)
        if not failed:
            names.append(k)
        counts.update(failed)
    extra = {}
    for k in LONGS:
        for how in METHODS[1:]:
            d = early(t, k, 2021, 2023, how)
            v = early(t, k, 2024, 2024, how)
            extra[k + "." + how] = dict(discovery=d, check=v, failed=screen(d, v))
    return dict(
        lot_controls=extra,
        through=DAYS[FIRST[2025] - 1],
        products=list(TARGETS),
        parts=PREFIX,
        names=sorted(names),
        failure_counts=counts,
        rules=table,
    )


def freeze(check):
    src.log("Checking inputs through 2024")
    result = select(build(prefix=True))
    publish(SEAL, result, check)
    require(read(SEAL) == result, "REPLAY_LIST")
    print("Selected", result["names"], "misses", dict(result["failure_counts"]))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    freeze(cli.parse_args().verify)
