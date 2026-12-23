"""Compare rolling weekly snapshots against the frozen archive. No access to the live weekly cursor."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
import argparse
from market_scope import WORK, HERE, prior, src, read, publish, require
from cashbook import track
from weekly_series import pending, fetch, reconcile, batch_start

FRIDAYS = ("2022-09-23", "2022-09-30", "2022-10-07", "2022-10-14")
STAGE = WORK / "rehearsal"


def file(end):
    return STAGE / f"{end}.json.gz"


def append(series, end, reader):
    left = (date.fromisoformat(end) - timedelta(days=6)).isoformat()
    oldest = batch_start(series, left)
    data = reader(oldest, end)
    rows = data["series"]
    new = [r for r in rows if r["day"] >= left]
    earlier = [r for r in rows if r["day"] < left]
    overlap = [r for r in series if r["day"] >= oldest]
    require([r["day"] for r in earlier] == [r["day"] for r in overlap], "SCHEDULE")
    for before, now in zip(overlap, earlier, strict=True):
        reconcile(before, now)
    updated = [r for r in series if r["day"] < oldest] + rows
    expected = [d for d in prior.dates()[0] if "2022-09-19" <= d <= end]
    require([r["day"] for r in updated] == expected, "WEEK_SESSION")
    snapshot = track(updated)
    summary = dict(
        end=end,
        added=len(new),
        overlap=len(earlier),
        pending_dates=sum(map(pending, updated)),
        open_positions=sum(r["base"]["open_from"] is not None for r in snapshot.values()),
        closed=sum(r["base"]["closed"] for r in snapshot.values()),
        observations=len(expected),
    )
    return updated, summary


def load(oldest, end):
    path = file(end)
    if path.is_file():
        return read(path)
    data = fetch(oldest, end)
    publish(path, data)
    return data


def collect():
    series = []
    for friday in FRIDAYS:
        series, rec = append(series, friday, load)
        src.log("historical_week", friday, rec["added"], rec["overlap"], rec["open_positions"])


def compare(check):
    series = []
    weeks = []
    counter = Counter()
    fragments = []
    for friday in FRIDAYS:
        chunk = (
            read(STAGE / f"{friday}.json.gz")
            if (STAGE / f"{friday}.json.gz").is_file()
            else read(HERE / "weekly-test.json.gz")[friday]
        )
        fragments.append(chunk)
        series, rec = append(series, friday, lambda left, end, c=chunk: c)
        weeks.append(rec)
    path = HERE / "receipts/05.json.gz"
    if not path.exists():
        path = WORK / "calendar-windows/05.json.gz"
    baseline = {r["day"]: r for r in read(path)["series"]}
    for used in series:
        original = baseline[used["day"]]
        for p, table in used["events"].items():
            cmp = original["events"][p]
            require(cmp.keys() == table.keys(), "REHEARSAL_KEYS")
            for name, event in table.items():
                ref = cmp[name]
                if not event:
                    require(ref == event, "REHEARSAL_IDLE")
                    counter["idle"] += 1
                    continue
                require(
                    event["side"] == ref["side"] and event["risk"] == ref["risk"] and event["months"] == ref["months"],
                    "REHEARSAL_VOTE",
                )
                counter["aligned_signals"] += 1
                for case, path in event["paths"].items():
                    goal = ref["paths"][case]
                    if isinstance(path, dict) and path["reason"] == "open":
                        require(
                            path["marks"] == goal["marks"][: len(path["marks"])] and goal["through"] > FRIDAYS[-1],
                            "OPEN_PREFIX",
                        )
                        counter["aligned_open_prefixes"] += 1
                    else:
                        require(path == goal, "REHEARSAL_EXIT")
                        counter["aligned_final_paths"] += 1
    require(weeks[2]["added"] == 0 and weeks[2]["observations"] == weeks[1]["observations"], "HOLIDAY")
    doc = {"dataset": "historical weekly rehearsal only", "scored_forward": 0, "weeks": weeks, "comparison": counter}
    publish(HERE / "weekly-test.json.gz", dict(zip(FRIDAYS, fragments, strict=True)), check)
    publish(HERE / "weekly-test.json", doc, check)
    print(doc)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--collect", action="store_true")
    mode.add_argument("--compare", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.collect:
        src.scoped(collect)
    else:
        compare(args.check)
