"""Freeze each annual choice from a separate prefix of observations, with no candidate refit inside a year."""

from __future__ import annotations
import argparse
from statistics import median

from swing_base import HERE, PRODUCTS, SCOPES, read, require, publish, dates, src
from swing_book import operate, summary, decode
from swing_tape import batches, file, destination
from swing_rules import POOLS, CORE

TARGETS = (2023, 2024, 2025, 2026)
TRAIN = ("base", "stress", "delay")


def trained_for(year):
    require(year in TARGETS, "OUTSIDE_ANNUAL_WALK")
    return HERE / "selection" / f"{year}.json.gz"


def history(year, project_files=False):
    """For a local first fit do not even open batch files containing the application year."""
    require(year in TARGETS, "BAD_YEAR")
    if project_files:
        days, _ = dates()
        records = {p: [] for p in PRODUCTS}
        for i, (lo, hi, _, _) in enumerate(batches()):
            if int(days[lo][:4]) >= year:
                break
            require(
                int(days[hi - 1][:4]) < year and file(i).with_suffix("").with_suffix(".run.json").exists(),
                "PREFIX_NOT_SEALED",
            )
            part = read(file(i))
            for p in PRODUCTS:
                records[p].extend(part["records"][p])
    for p in PRODUCTS:
        prior = records[p] if project_files else [x for x in read(destination(p)) if int(x[0][:4]) < year]
        days = [d for d in dates()[1][p] if int(d[:4]) < year]
        require([q[0] for q in prior] == days and int(days[-1][:4]) == year - 1, "HISTORY_GAP")
        yield p, [decode(p, x) for x in prior]


def training(tables, scope):
    base = tables["base"]
    checks = {
        "sample": base["trades"] >= 12,
        "years": sum(v > 0 for v in base["annual"].values()) >= 2,
        "conditions": all(tables[c]["net"] > 0 for c in TRAIN),
        "ex1": base["ex1"] > 0,
        "funded": all(not tables[c]["margin_call"] for c in TRAIN),
        "budget": scope == "one" or all(not tables[c]["breach"] for c in TRAIN),
    }
    external = (
        checks["conditions"] and checks["funded"] and checks["budget"] and min(tables[c]["trades"] for c in TRAIN) >= 12
    )
    retain = ("annual", "trades", "net", "ex1", "score", "breach", "margin_call", "dd")
    return dict(
        trials={c: {k: tables[c][k] for k in retain} for c in TRAIN},
        passed=all(checks.values()),
        external=external,
        failed=[k for k, v in checks.items() if not v],
        score=min(tables[c]["score"] for c in TRAIN),
    )


def ranked(p, stats):
    candidates = [q for q in POOLS[p] if stats[q]["passed"]]
    return max(candidates, key=lambda q: stats[q]["score"], default=None)


def elsewhere(p, by_product):
    """No return, trade count or risk outcome for p enters this ranking."""
    logs = {}
    for key in CORE:
        other = [by_product[q][key] for q in PRODUCTS if q != p]
        rows = sum(k["external"] for k in other)
        mid = median(z["score"] for z in other)
        logs[key] = dict(n=rows, median=mid, ok=rows >= 5 and mid > 0)
    return max([k for k in CORE if logs[k]["ok"]], key=lambda k: logs[k]["median"], default=None), logs


def fit(year, inputs, throttle=True):
    results = {k: {} for k in SCOPES}
    pace = src.Pacer()
    for p, records in inputs:
        require(records and all(r.year < year for r in records), "FUTURE_IN_FIT")
        for scope in SCOPES:
            stats = {}
            for rule in POOLS[p]:
                raw = {name: summary(operate(p, records, rule, scope, name)) for name in TRAIN}
                stats[rule] = training(raw, scope)
            results[scope][p] = stats
            if throttle:
                pace.pace()
    choices = {k: {} for k in SCOPES}
    for scope, by_product in results.items():
        for p in PRODUCTS:
            pick = ranked(p, by_product[p])
            ex, details = elsewhere(p, by_product)
            choices[scope][p] = dict(own=pick, external=ex, neighbors=details)
    return dict(through=year - 1, target=year, evaluations=results, choices=choices)


def execute(year, check=False):
    source = history(year, project_files=not check)
    result = fit(year, source)
    publish(trained_for(year), result, check)
    print(year, "verified" if check else "frozen", "decision slots", sum(len(v) for v in result["choices"].values()))


def schedule_of(p, scope, kind, studies):
    require(kind in ("own", "external", "stage"), "UNKNOWN_METHOD")
    require(all(studies[y]["through"] == y - 1 and studies[y]["target"] == y for y in TARGETS), "MISALIGNED")
    if kind == "stage":
        key = studies[2024]["choices"][scope][p]["own"]
        return {y: key for y in TARGETS if y >= 2024}
    return {y: studies[y]["choices"][scope][p][kind] for y in TARGETS}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("target", type=int, choices=TARGETS, nargs="?")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for key in [args.target] if args.target else TARGETS:
        execute(key, check=args.check)
