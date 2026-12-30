"""Independent expanding-window receipts. Physically read only the closed training-year files."""

from __future__ import annotations
import argparse

from spread_source import DAYS, HERE, PRODUCTS, TIERS, YEARS, read, publish, require, src
from spread_collect import inputs, part, windows, STAGE, DEST
from spread_account import Panel, operate, identity, selection, TRAIN_CASES
from spread_signals import KEYS


def history(year, stage):
    require(year in YEARS[2:], "YEAR")
    data = []
    base = STAGE if stage else DEST
    require((read(STAGE / "inputs.json") if stage else read(HERE / "collection.json")["inputs"]) == inputs(), "DRIFT")
    for n, (lo, hi, end, _) in enumerate(windows()):
        if int(DAYS[lo][:4]) >= year:
            break
        require(int(DAYS[end - 1][:4]) < year, "TRAINING_HORIZON")
        if stage:
            require(read(STAGE / f"{n:02}.done.json")["index"] == n, "PARTIAL")
        rows = read(part(base, n))["series"]
        require([r["day"] for r in rows] == list(DAYS[lo:hi]), "TRAINING_WINDOW")
        data.extend(rows)
    require(tuple(row["day"] for row in data) == tuple(d for d in DAYS if int(d[:4]) < year), "TRAINING_DATES")
    return data


def train(archive, p, pace=None):
    # Do not pad the training period with validation dates.
    dates = tuple(v["day"] for v in archive)
    panel = Panel(dates, {k: tuple(v["markets"].get(p, {}).get("signals", {}).get(k) for v in archive) for k in KEYS})
    data = {}
    hits = {}
    for k in KEYS:
        for tier in TIERS:
            ms = {c: operate(panel, c, k, tier).metric for c in TRAIN_CASES}
            clean = {
                case: {f: m[f] for f in ("trades", "ex1", "dd", "breach", "margin_call", "over_cap", "incomplete")}
                for case, m in ms.items()
            }
            data[k, tier] = clean
            hits[identity(k, tier)] = [
                [m["trades"], m["ex1"], m["dd"], m["breach"], m["margin_call"], m["over_cap"], m["incomplete"]]
                for m in clean.values()
            ]
        if pace:
            pace.pace()
    chosen, score, count = selection(data)
    return dict(
        selection=dict(pick=identity(*chosen) if chosen else None, training_end=dates[-1], eligible=count, score=score),
        inputs=hits,
    )


def file(year):
    return HERE / "decisions" / (str(year) + ".json.gz")


def compare(products):
    for y in YEARS[2:]:
        info = read(file(y))
        for p in PRODUCTS:
            require(info["products"][p]["selection"] == products[p]["choices"][str(y)], "LATER_INPUT_CHANGED_CHOICE")


def run(year, check=False):
    data = history(year, not check)
    pace = src.Pacer()
    products = {p: train(data, p, pace) for p in PRODUCTS}
    output = dict(
        year=year,
        training_days=len(data),
        cases=TRAIN_CASES,
        fields=["trades", "ex1", "dd", "breach", "margin_call", "over_cap", "incomplete"],
        products=products,
    )
    publish(file(year), output, check)
    print("prior dates", year, len(data), "not in cash", sum(bool(v["selection"]["pick"]) for v in products.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("year", type=int, choices=YEARS[2:])
    parser.add_argument("--check", action="store_true")
    a = parser.parse_args()
    run(a.year, a.check)
