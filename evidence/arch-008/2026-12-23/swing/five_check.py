"""Replicate finer execution on all frozen ideas. No retraining or selection after the primary screen."""

from __future__ import annotations
import argparse
from collections import Counter

from swing_base import HERE, PRODUCTS, YEARS, SCOPES, CASES, NAMES, read, publish, require, src
from fine_collect import OUT, yearfile, binding
from swing_tape import destination
from swing_paths import Result
from swing_book import decode, summary
from swing_eval import EVALUATION, get_studies, paths, names, MIX
from swing_export import csvbytes, cash
from swing_labels import MODE, SCENARIOS, label
from swing_statistics import resample, screening, stage_test

SOURCE = HERE / "five-derived.json.gz"
REVIEW = HERE / "five-summary.json"


def assemble():
    proof = read(OUT / "input.json")
    require(proof == binding(), "CHECK_REBUILD")
    receipts = {str(y): read(yearfile(y)) for y in YEARS}
    publish(SOURCE, dict(provenance=proof, years=receipts))


def reapply(record, change):
    original = Result(*record)
    require(
        change
        and set(change)
        <= {"reason", "opening", "closing", "opening2", "closing2", "marks", "gap", "margin", "thin", "tie"},
        "BAD_FINE_FIELD",
    )
    leg = original._replace(**change)
    require(len(original.marks) == len(leg.marks) and original.marks[:-1] == leg.marks[:-1], "FINE_CLOSE_DATE")
    require(all(getattr(original, k) != getattr(leg, k) for k in change), "UNCHANGED_DELTA")
    require(leg.margin > 0 and min(leg.opening, leg.closing, leg.opening2, leg.closing2) >= 0, "FINE_FEES")
    require(all(v in (0, 1) for v in (leg.thin, leg.gap, leg.tie)), "FLAGS")
    require(
        leg.reason in ("target", "stop", "time", "roll", "cut") and (not leg.gap or leg.reason == "stop"), "FINE_EXIT"
    )
    require(not leg.tie or leg.reason == "stop", "FINE_TIE")
    return leg


def adjust(p, receipts):
    data = read(destination(p))
    days = {row[0]: row for row in data}
    tally = Counter()
    for y in YEARS:
        unit = receipts[str(y)]
        counts = unit["coverage"][p]
        year = [k for k in days if k.startswith(str(y))]
        require(unit["year"] == y and counts["dates"] == len(year), "FIVE_YEAR")
        require(counts["paths"] == sum(len(days[d][4]) for d in year), "FIVE_COVERAGE")
        refs = set()
        changed = Counter()
        for day, key, diff in unit["differences"][p]:
            require(day in year and (day, key) not in refs, "DOUBLE_CHANGE")
            refs.add((day, key))
            entry = days[day][4]
            entry[key] = reapply(entry[key], diff)
            changed["changed_cash"] += int(bool(set(diff) & {"marks", "opening", "closing", "opening2", "closing2"}))
            for k, col in (
                ("margin", "changed_margin"),
                ("reason", "changed_protection"),
                ("gap", "changed_gap"),
                ("thin", "changed_thin"),
            ):
                changed[col] += int(k in diff)
        require(all(changed[k] == counts.get(k, 0) for k in changed), "CHECKED_DELTA")
        tally.update(counts)
    require(tally["fills"] + tally["band"] + tally["empty"] == tally["paths"], "MISSING_RECONSTRUCTION")
    return [decode(p, r) for r in data], dict(tally)


def review(p, sc, k, ledgers, source):
    recalculated = {c: summary(v) for c, v in ledgers.items()}
    primary = source["metrics"]
    base = recalculated["base"]
    note = {}
    if k == "stage":
        v = stage_test(ledgers, recalculated, sc, source["stage"]["key"])
        note["diagnostic"] = v["diagnostic"]
    else:
        family = k if k in MIX else "fixed"
        bounds = resample(p, sc, k, family, ledgers["base"].net)
        gate = screening(recalculated, sc, family, bounds)
        note.update({field: gate[field] for field in ("pre", "nominal", "strong")})
    data = []
    for case in CASES:
        old = primary[case]
        new = recalculated[case]
        require(new["trades"] == old["trades"] if sc == "one" else True, "LOT_COUNT")
        data.append(
            [
                NAMES[p],
                p,
                MODE[sc],
                label(k),
                k,
                SCENARIOS[case],
                old["trades"],
                new["trades"],
                cash(old["net"]),
                cash(new["net"]),
                cash(new["net"] - old["net"]),
                cash(new["dd"]),
                cash(new["ex3"]),
                old["gaps"],
                new["gaps"],
                old["ties"],
                new["ties"],
                old["thin"],
                new["thin"],
                old["breach"],
                new["breach"],
                new["margin_call"],
            ]
        )
    note.update(
        net=base["net"],
        delta=base["net"] - primary["base"]["net"],
        breach=base["breach"],
        stress=recalculated["stress"]["net"],
        delay=recalculated["delay"]["net"],
        thin=recalculated["thin"]["net"],
        annual=base["annual"],
        ex3=base["ex3"],
        changed_sign=(base["net"] > 0) != (primary["base"]["net"] > 0),
    )
    return note, data


def run(check=False):
    receipts = read(SOURCE)
    require(receipts["provenance"] == binding(), "CHECK_SOURCE")
    official = read(EVALUATION)["results"]
    proof = read(HERE / "scope.json")["projections"]
    frozen = get_studies()
    rows = [
        [
            "品种",
            "代码",
            "口径",
            "规则",
            "标识",
            "情景",
            "15分钟笔数",
            "5分钟笔数",
            "15分钟净额元",
            "5分钟净额元",
            "差异元",
            "5分钟日末回撤元",
            "5分钟剔除三笔元",
            "15分钟跳空",
            "5分钟跳空",
            "15分钟双触",
            "5分钟双触",
            "15分钟薄量",
            "5分钟薄量",
            "15分钟超限",
            "5分钟超限",
            "5分钟保证金缺口",
        ]
    ]
    results = {q: {} for q in SCOPES}
    coverage = {}
    stats = {q: Counter() for q in SCOPES}
    totals = Counter()
    pace = src.Pacer()
    for p in PRODUCTS:
        data, counts = adjust(p, receipts["years"])
        coverage[p] = counts
        ref = proof["products"][p]
        require(
            (counts["dates"], 5 * counts["bars"], counts["entries"], counts["paths"])
            == (ref["days"], ref["minutes"], ref["features"], ref["paths"]),
            "FINE_MATCH",
        )
        totals.update(counts)
        for q in SCOPES:
            entries = results[q][p] = {}
            for key in names(p):
                ledgers = paths(p, data, key, q, frozen)
                z, details = review(p, q, key, ledgers, official[q][p]["trials"][key])
                rows.extend(details)
                entries[key] = z
                counter = stats[q]
                counter["compared"] += 1
                counter["changed_cash"] += int(z["delta"] != 0)
                counter["changed_sign"] += int(z["changed_sign"])
                if key not in MIX:
                    counter["fixed_positive"] += int(z["net"] > 0)
                for flag in ("pre", "nominal", "strong", "diagnostic"):
                    counter[flag] += int(z.get(flag, False))
                pace.pace()
    require(len(rows) == 1 + 2 * 10 * 16 * 9 and totals["bars"] == 1046967, "FIVE_SUMMARY")
    publish(HERE / "five.csv", csvbytes(rows), check)
    publish(REVIEW, dict(results=results, by_product=coverage, counts=totals, comparison=stats), check)
    print(dict(totals), {q: dict(v) for q, v in stats.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--assemble", action="store_true")
    group.add_argument("--check", action="store_true")
    options = parser.parse_args()
    if options.assemble:
        assemble()
    run(options.check)
