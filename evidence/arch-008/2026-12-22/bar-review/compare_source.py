"""Recheck the common cohort in a fresh native historical stream. Never output raw rows."""

from __future__ import annotations

import gzip
import json

from collections import Counter
from audit import check, read
from screen import OUT, HERE, COSTS, validate_identity, validate_protocol
from retained import summarize, verify_totals, PRIOR
from repeat_bars import CHECKS
from stream import write_once


def compare(original, rerun):
    if original.get("instrument") != rerun.get("instrument") or original["trading_day"] != rerun["trading_day"]:
        raise ValueError("WRONG_SOURCE_SCOPE")
    differences = sorted(k for k in set(original) | set(rerun) if original.get(k) != rerun.get(k))
    return dict(
        minutes=original["source_minutes"],
        repeated_minutes=rerun["source_minutes"],
        same_stream=original["minute_sha256"] == rerun["minute_sha256"]
        and original["prior_sha256"] == rerun["prior_sha256"],
        same_trials=original["arms"] == rerun["arms"],
        fields_with_differences=differences,
    )


def match(rows, signals):
    result = Counter()
    matched_hits = set()
    timed_hits = set()
    cross = Counter()
    for event in rows:
        result["inputs"] += 1
        if event["day"] not in CHECKS:
            result["outside_dates"] += 1
            continue
        key = (event["day"], event["boundary"])
        signal = signals.get(key)
        if signal is None:
            result["outside_grid"] += 1
            continue
        result["on_grid"] += 1
        if signal == "UNAVAILABLE":
            result["missing"] += 1
            continue
        result["evaluated"] += 1
        if not event["early"]:
            result["on_time"] += 1
            if event["old"] == "DEFER":
                result["on_time_defer"] += 1
        if signal == "NO_SIGNAL":
            continue
        check(signal in {"LONG", "SHORT"}, "UNEXPECTED_SIGNAL")
        result["raw_hits"] += 1
        matched_hits.add(key)
        if not event["early"]:
            timed_hits.add(key)
            result["timely_hits"] += 1
            cross[event["old"]] += 1
    result["unique_raw_hits"] = len(matched_hits)
    result["unique_timely_hits"] = len(timed_hits)
    return dict(cohort=result, old_at_timely_hits=cross)


def verify(data, reported, original, selection):
    check(data["days"] == list(CHECKS) and set(data["instruments"]) == set(COSTS), "INCOMPLETE_RERUN")
    check(
        data["execution_authority"] is False and data["order_calls"] == data["provider_model_calls"] == 0,
        "SIDE_EFFECTS",
    )
    for sym, v in data["instruments"].items():
        check(set(v["days"]) == set(CHECKS) and v["arm"] == selection[sym]["arm"], "INCOMPLETE_OR_CHANGED")
        for day, c in v["days"].items():
            baseline = next(r for r in original[sym] if r["trading_day"] == day)
            check(c["same_stream"] and c["same_trials"] and not c["fields_with_differences"], "SOURCE_RERUN_DIFFERS")
            check(c["repeated_minutes"] == c["minutes"] == baseline["source_minutes"], "REPEATED_MINUTES")
            check(c["signals"] == baseline["arms"][v["arm"]]["candidates"], "SLOT_SIGNALS")
        a = Counter(v["cohort"])
        old = reported["instruments"][sym]
        check(a["inputs"] == old["rounds"] == a["on_grid"] + a["outside_dates"] + a["outside_grid"], "COHORT_COVERAGE")
        check(a["outside_dates"] == old["post"] and a["on_grid"] == a["missing"] + a["evaluated"], "COHORT_SCOPE")
        check(0 <= a["unique_timely_hits"] <= a["timely_hits"] <= a["on_time"] <= a["evaluated"], "ON_TIME")
        check(a["timely_hits"] == sum(v["old_at_timely_hits"].values()) <= a["raw_hits"] <= a["evaluated"], "RAW_HITS")
        check(all(0 <= m <= old["old"].get(k, 0) for k, m in v["old_at_timely_hits"].items()), "INVALID_CROSS")
        check(
            0 <= a["unique_raw_hits"] <= min(a["raw_hits"], sum(i["signals"] for i in v["days"].values())),
            "UNIQUE_COUNT",
        )


def main():
    validate_protocol()
    archive = json.loads(gzip.decompress((HERE / "derived.json.gz").read_bytes()))
    validate_identity(archive["identity"])
    selection = read("selection.json")["instruments"]
    events = json.loads((OUT / "original-observations.json").read_text())
    retained = read("retained.json")
    check(summarize(events) == retained, "DIFFERENT_ORIGINAL_EVENTS")
    verify_totals(retained, json.loads(PRIOR.read_text()))
    result = {}
    for sym in COSTS:
        days = {}
        labels = {}
        repeated = json.loads((OUT / "repeated" / (sym + ".json")).read_text())
        for day, item in repeated.items():
            check(item["arm"] == selection[sym]["arm"], "ARM_CHANGED")
            original = next(r for r in archive["rows"][sym] if r["trading_day"] == day)
            comparison = compare(original, item["verified"])
            for at, label in item["signals"].items():
                labels[(day, at)] = label
            days[day] = dict(**comparison, signals=sum(k in {"LONG", "SHORT"} for k in item["signals"].values()))
        paired = match([x for x in events if x["name"] == sym], labels)
        result[sym] = dict(days=days, arm=selection[sym]["arm"], **paired)
        print(sym, "same-minute hits", paired["cohort"]["raw_hits"], "at or after +3s", paired["cohort"]["timely_hits"])
    body = dict(days=list(CHECKS), instruments=result, execution_authority=False, provider_model_calls=0, order_calls=0)
    verify(body, retained, archive["rows"], selection)
    write_once(HERE / "repeat.json", body)


if __name__ == "__main__":
    main()
