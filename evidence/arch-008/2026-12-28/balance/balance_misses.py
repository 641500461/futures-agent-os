"""Miss every original entry in isolation. Reallocate from the next exchange date and preserve all later cash effects."""

from __future__ import annotations

import argparse
from balance_rules import HERE, SPECS, STRESS_BOOKS, STARTS, BOTH, require, read, publish, src, build
from balance_eval import CASH
from protect_eval import verdict
from protect_dependence import omitting
from protect_book import operate, summary

OUTPUT = HERE / "single-miss.json.gz"


def members(funds):
    """Predeclared portfolio universe plus three explanatory single-product checks."""
    no = {c: [] for c in BOTH}
    tests = set(STRESS_BOOKS) | {"AV", "CA", "CR"}
    for n, spec in SPECS.items():
        if len(spec.rules) == 1:
            continue
        v = dict(metrics=funds["2021"]["scores"][n], recent=funds["2023"]["scores"][n], bounds=no, recent_bounds=no)
        if verdict(v)["cost_and_tail"]:
            tests.add(n)
    return sorted(tests)


def omit_in_turn(x, spec, year, c, target, pace=None):
    b = operate(x, spec, c, first=year)
    require(summary(b, True) == target, "MISS_CONTROL")
    offset = len(x.days) - len(b.days)
    out = []
    for i, t in enumerate(b.orders):
        out.append(omitting(x, b, spec, c, year, t, offset))
        if pace and i % 12 == 11:
            pace.pace()
    require(out and len(out) == target["trades"], "ONE_TEST_PER_TRADE")
    return dict(
        rows=out,
        worst=min(range(len(out)), key=lambda i: out[i]["net"]),
        tail_worst=min(range(len(out)), key=lambda i: out[i]["tail"]),
        worst_net=min(r["net"] for r in out),
        worst_tail=min(r["tail"] for r in out),
        positive=sum(r["net"] > 0 for r in out),
        positive_tail=sum(r["tail"] > 0 for r in out),
        no_over=sum(r["healthy"] for r in out),
        all_years=sum(r["worst_year"] > 0 for r in out),
    )


def evaluate(check=False):
    funds = read(CASH)
    names = members(funds)
    x, _ = build()
    pace = src.Pacer()
    out = {}
    for year in STARTS:
        output = out[str(year)] = {}
        for c in BOTH:
            trials = output[c] = {}
            count = 0
            for i, n in enumerate(names, 1):
                target = funds[str(year)]["scores"][n][c]
                trials[n] = omit_in_turn(x, SPECS[n], year, c, target, pace)
                count += target["trades"]
                pace.pace()
                if i % 10 == 0 or i == len(names):
                    print("One miss", year, c, i, len(names), count, flush=True)
    publish(OUTPUT, out, check)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    evaluate(arg.parse_args().check)
