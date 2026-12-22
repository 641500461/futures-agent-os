"""Second calculation over derived receipts. Standard library only, no strategy imports."""

import argparse
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal as D
import gzip
import json
from pathlib import Path
from random import Random

HERE = Path(__file__).resolve().parent
ARMS = ("PULLBACK_RESUME", "RANGE_BREAKOUT")
DELAYS = ("60", "180", "240")


def read(name):
    return json.loads((HERE / name).read_text())


def check(test, message):
    if not test:
        raise ValueError(message)


def stress(trade, parameters, side):
    if trade["status"] == "UNRESOLVED":
        return
    check(trade["status"] == "CLOSED" and trade["exit"] in ("TARGET", "STOP", "TIME"), "EXIT_KIND")
    fees = parameters["fees"]

    def variable(key):
        return D(fees[key]["value"]) if fees[key]["basis"] == "NOTIONAL_RATE" else D(0)

    step = D(parameters["tick_size"]) * D(parameters["multiplier"])
    impact = step * (2 + side * (variable("open") - variable("close_today")))
    zero, one, two = [D(trade["net"][str(k)]) for k in range(3)]
    check(zero - one == one - two == impact > 0, "INCORRECT_PER_LEG_COST")


def receipt(row, prior, parameters):
    today = date.fromisoformat(row["trading_day"])
    previous = date.fromisoformat(prior)
    expected = {"AM1": (today, 540, 3), "AM2": (today, 630, 2), "PM": (today, 810, 5)}
    if row["instrument"] != "DCE.LH2701" and (today - previous).days == (3 if previous.weekday() == 4 else 1):
        expected["NIGHT"] = (previous, 1260, 8)
    check(set(row["phase_minutes"]) == set(expected), "SESSION_DATES")
    check(sum(v[2] for v in expected.values()) == row["slots"] >= row["ready"] >= 0, "SLOT_COUNT")
    check(sum(row["phase_minutes"].values()) <= row["source_minutes"], "SOURCE_COUNT")
    if row["source_minutes"] and not row["backwards"] and not row["missing_ids"]:
        check(row["last_id"] - row["first_id"] + 1 == row["source_minutes"], "SOURCE_SEQUENCE")
    check(set(row["arms"]) == set(ARMS), "MISSING_ARM")
    screened = 0
    for arm in row["arms"].values():
        check(sum(arm["directions"].values()) == arm["candidates"] <= row["ready"], "DIRECTION_COVERAGE")
        check(arm["candidates"] + sum(arm["reasons"].values()) == row["slots"], "BLOCKER_COVERAGE")
        check(set(arm["trials"]) == set(DELAYS), "MISSING_DELAY")
        for delay, path in arm["trials"].items():
            t = path["trade"]
            attempts = sum(path["rejections"].values()) + int(bool(t))
            check(attempts <= arm["candidates"] and (t or attempts == arm["candidates"]), "CANDIDATE_COVERAGE")
            if not t:
                continue
            when = datetime.fromisoformat(t["time"])
            check(when.utcoffset() == timedelta(hours=8) and when.second == 0 and when.microsecond == 0, "CLOCK")
            check(
                any(
                    when.date() == day and when.hour * 60 + when.minute - start in range(30, 30 + count * 10, 10)
                    for day, start, count in expected.values()
                ),
                "OUTSIDE_SLOT",
            )
            check(60 * t["delay_minutes"] == int(delay) < 300, "ENTRY_LATENCY")
            check(t["direction"] in {"LONG", "SHORT"} and arm["directions"][t["direction"]] > 0, "TRADE_DIRECTION")
            side = 1 if t["direction"] == "LONG" else -1
            for trade, sign in ((t, side), (t["opposite"], -side)):
                stress(trade, parameters, sign)
                if trade["status"] == "CLOSED":
                    elapsed = trade["exit_minute"]
                    check(t["delay_minutes"] <= elapsed <= 15, "EXIT_CLOCK")
                    check(trade["exit"] != "TIME" or elapsed == 15 and not trade["intrabar"], "EARLY_CLOCK_EXIT")
                    check(not trade["intrabar"] or elapsed < 15, "LATE_BARRIER")
                    check(not trade["ambiguous"] or trade["intrabar"] and trade["exit"] == "STOP", "BAR_TIE")
                    screened += 1
    return screened


def lower_mean(days):
    if None in days:
        return None
    # Roll individual observations, without the scorer's precomputed block sums.
    rng = Random(20261222)
    simulations = []
    for _ in range(10000):
        sample = []
        while len(sample) < len(days):
            index = rng.randrange(len(days))
            sample.extend((days + days)[index : index + 5])
        simulations.append(sum(sample[: len(days)]) / len(days))
    return sorted(simulations)[49]


def check_path(rows, arm, delay, published, halted=False):
    daily = []
    closed = []
    rejected = Counter()
    capped = unresolved = 0
    for row in rows:
        path = row["arms"][arm]
        t = path["trials"][delay]
        if halted:
            daily.append(None)
            continue
        rejected.update(t["rejections"])
        trade = t["trade"]
        capped += path["candidates"] - sum(t["rejections"].values()) - int(bool(trade))
        if trade and trade["status"] != "CLOSED":
            unresolved += 1
            daily.append(None)
            halted = True
            continue
        if trade:
            closed.append(trade)
        daily.append(D(trade["net"]["1"]) if trade else D(0))
    check(daily == [D(n) if n is not None else None for n in published["daily"]], "DAILY_NET")
    check(unresolved == published["unresolved"] and dict(rejected) == published["rejected"], "INTERRUPTION")
    check(
        len(closed) == published["closed"] and sum(d is not None and d > 0 for d in daily) == published["win"], "CLOSED"
    )
    check(sum(t["ambiguous"] for t in closed) == published["ambiguous"], "DOUBLE_TOUCH")
    check(Counter(t["exit"] for t in closed) == published["exits"], "EXIT_CAUSE")
    check(sum(t["gap"] for t in closed) == published["gap_trades"], "POSITION_GAPS")
    control = [t["opposite"] for t in closed if t["opposite"]["status"] == "CLOSED"]
    check(len(control) == published["matched"], "CONTROL_PAIRS")
    check(sum(D(t["net"]["1"]) for t in control) == D(published["opposite"]), "MATCHED_CONTROL_NET")
    for k in ("0", "1", "2"):
        check(sum(D(t["net"][k]) for t in closed) == D(published["net"][k]), "TOTAL_NET")
    curve = [D(0)]
    for v in daily:
        if v is not None:
            curve.append(curve[-1] + v)
    check(max(max(curve[: k + 1]) - v for k, v in enumerate(curve)) == D(published["drawdown_cny"]), "DRAWDOWN")
    return daily, capped


def audit_instrument(name, rows, calendar, selected, result, costs):
    check(len(rows) == 118 and [r["trading_day"] for r in rows] == calendar[-118:], "SCOPE_DATES")
    tested_paths = 0
    for row in rows:
        check(row["instrument"] == name, "CONTRACT")
        if row["higher"]:
            idx = calendar.index(row["trading_day"])
            today = date.fromisoformat(row["trading_day"])
            this_week = today - timedelta(days=today.weekday())
            priors = [date.fromisoformat(s) for s in calendar[:idx] if date.fromisoformat(s) < this_week]
            days = [d for d in priors if d.isocalendar()[:2] == priors[-1].isocalendar()[:2]]
            check(
                row["higher"]
                == dict(
                    previous=calendar[idx - 1],
                    week_begin=days[0].isoformat(),
                    week_end=days[-1].isoformat(),
                    days=len(days),
                ),
                "DAY_OR_WEEK_LEAKAGE",
            )
            check(bool(row["prior_sha256"]), "NO_DAILY_SOURCE")
        else:
            check(not row["ready"], "MISSING_CONTEXT")
        tested_paths += receipt(row, calendar[calendar.index(row["trading_day"]) - 1], costs["parameters"])
    training = rows[:65]
    scores = selected["scores"]
    for arm in ARMS:
        check_path(training, arm, "180", scores[arm])
    eligible = [k for k in ARMS if scores[k]["closed"] >= 12 and scores[k]["unresolved"] == 0]
    choice = max(eligible or ARMS, key=lambda k: D(scores[k]["net"]["1"]))
    check(choice == selected["arm"] == result["arm"], "WRONG_SELECTION")
    check(selected["eligible"] == (bool(eligible) and D(scores[choice]["net"]["1"]) > 0), "DEVELOPMENT_ELIGIBILITY")
    counts = {}
    for key, start, end in (("development", 0, 65), ("first", 65, 92), ("second", 92, 118), ("test", 65, 118)):
        group = result[key]
        subset = rows[start:end]
        check(group["dates"] == len(subset), "SEGMENT_LENGTH")
        check(
            group["observed"] == sum(bool(r["higher"]) and all(r["phase_minutes"].values()) for r in subset), "COVERAGE"
        )
        for field in ("source_minutes", "slots", "ready", "backwards", "missing_ids"):
            check(sum(r[field] for r in subset) == group[field], "SOURCE_TOTAL")
        check(sum(r["arms"][choice]["candidates"] for r in subset) == group["candidates"], "SIGNALS")
        for delay in DELAYS:
            halted = any(
                (r["arms"][choice]["trials"][delay]["trade"] or {}).get("status") == "UNRESOLVED" for r in rows[:start]
            )
            daily, capped = check_path(subset, choice, delay, group["paths"][delay], halted)
            if key == "test":
                counts[delay] = capped
                if delay == "180":
                    bound = result["lower_mean_cny"]
                    check(lower_mean(daily) == (D(bound) if bound is not None else None), "BLOCK_QUANTILE")
    for alternate, report in result["alternate"].items():
        for delay in DELAYS:
            halted = any(
                (r["arms"][alternate]["trials"][delay]["trade"] or {}).get("status") == "UNRESOLVED" for r in training
            )
            check_path(rows[65:], alternate, delay, report["paths"][delay], halted)
    between = Counter(
        b["first_id"] - a["last_id"] - 1 for a, b in zip(rows, rows[1:]) if a["source_minutes"] and b["source_minutes"]
    )
    return dict(
        dates=len(rows),
        raw_count=sum(r["source_minutes"] for r in rows),
        outside_selected_phases=sum(r["source_minutes"] - sum(r["phase_minutes"].values()) for r in rows),
        no_phase_minutes=[r["trading_day"] + "/" + k for r in rows for k, v in r["phase_minutes"].items() if not v],
        day_week_covered=sum(bool(r["higher"]) for r in rows),
        between_window_ids={str(k): v for k, v in between.items()},
        cost_checks_including_controls=tested_paths,
        test_after_daily_cap=counts,
    )


def calculate():
    source = json.loads(gzip.decompress((HERE / "derived.json.gz").read_bytes()))
    selected = read("selection.json")["instruments"]
    result = read("results.json")
    costs = read("costs.json")
    check(list(map(len, result["calendar"])) == [65, 27, 26], "FROZEN_CALENDAR")
    check(sum(result["calendar"], []) == source["calendar"][-118:], "SPLIT_ALIGNMENT")
    check(
        len(costs) == 10 and set(costs) == set(source["rows"]) == set(result["instruments"]) == set(selected),
        "UNIVERSE",
    )
    return {
        n: audit_instrument(n, source["rows"][n], source["calendar"], selected[n], result["instruments"][n], costs[n])
        for n in costs
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--record", action="store_true")
    args = p.parse_args()
    report = calculate()
    out = HERE / "audit-summary.json"
    if args.record and not out.exists():
        out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    check(report == read(out.name), "PUBLISHED_AUDIT_CHANGED")
    print(
        "Verified",
        len(report),
        "contracts,",
        sum(v["dates"] for v in report.values()),
        "contract-days,",
        sum(v["cost_checks_including_controls"] for v in report.values()),
        "closed paths including controls",
    )


if __name__ == "__main__":
    main()
