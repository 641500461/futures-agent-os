"""Independent narrower-clock policy accounts. This sensitivity cannot upgrade a failed test."""

from __future__ import annotations

from collections import Counter
import argparse

from market_scope import HERE, PRODUCTS, prior, publish, read, require, src
from specialized_eval import archive_series, TARGET
from specialized_rules import studies
from verify_five import fingerprint, CASES, intervals
from cashbook import operate

DEST = HERE / "subbar-results.json.gz"


def revised(data, edits):
    by = {(v["day"], v["product"], v["key"], v["case"]): v["update"] for v in edits}
    require(len(by) == len(edits), "DUPLICATE_EDIT")
    result = []
    for row in data:
        d = row["day"]
        exposures = {}
        for p, table in row["events"].items():
            changes = {}
            for k, r in table.items():
                changes[k] = r
                if r:
                    paths = {key: by.pop((d, p, k, key), r["paths"][key]) for key in ("base", "delay")}
                    changes[k] = {**r, "paths": paths}
            exposures[p] = changes
        result.append(dict(day=d, events=exposures))
    require(not by, "EDIT_OUTSIDE_SCOPE")
    return result


def distinct(a, b):
    older = {v.begin: v for v in a.orders}
    newer = {v.begin: v for v in b.orders}
    common = older.keys() & newer.keys()
    return dict(
        original_only=len(older.keys() - common),
        fine_only=len(newer.keys() - common),
        on_both=len(common),
        difference=b.metric["net"] - a.metric["net"],
        changed_net=sum(older[k].priced.net != newer[k].priced.net for k in common),
        new_cost=b.metric["fee"] + b.metric["slip"],
        new_fills=len(newer),
        net=b.metric["net"],
        breach=b.metric["breach"],
        incomplete=b.metric["incomplete"],
        margin_call=b.metric["margin_call"],
        dd=b.metric["dd"],
        thin=b.metric["thin"],
    )


def compare(check=False):
    raw, stats = archive_series()
    original = read(TARGET)
    gathered = read(HERE / "subbar-collection.json")
    edits = read(HERE / "subbar-edits.json.gz")
    require(gathered["inputs"] == fingerprint(), "FIVE_INPUT")
    chunks = gathered["batches"]
    require(len(chunks) == len(intervals()) and all(v["index"] == i for i, v in enumerate(chunks)), "FIVE_SERIES")
    fresh = revised(raw, edits)
    coverage = {}
    fixed = {}
    pace = src.Pacer()
    for p in PRODUCTS:
        c = sum((Counter(v["counts"][p]) for v in chunks), Counter())
        require(c["main5"] == stats[p]["main_bars"] * 3 and c["later5"] == stats[p]["later_bars"] * 3, "FIVE_SCOPE")
        require(c["same"] + sum(v["product"] == p for v in edits) == c["projections"], "FIVE_DIFFS")
        coverage[p] = c
        fixed[p] = {}
        for scope in prior.SCOPES:
            fixed[p][scope] = {}
            for study in studies(p):
                values = {}
                for case in CASES:
                    first = operate(raw, p, study.key, scope, case)
                    second = operate(fresh, p, study.key, scope, case)
                    require(first.metric == original["fixed"][p][scope][study.key]["metrics"][case], "ORIGINAL_CHANGED")
                    values[case] = distinct(first, second)
                fixed[p][scope][study.key] = values
                pace.pace()
    out = dict(coverage=coverage, comparison=fixed)
    publish(DEST, out, check)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    compare(parser.parse_args().check)
