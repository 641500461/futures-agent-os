"""Append closed exchange weeks and extend real, still-open projections from their original entry."""

from __future__ import annotations

from datetime import date, timedelta, datetime
from market_scope import LAST, PRODUCTS, ZONE, history, dated, require, src, prior
from panel import Panel
from project_day import projections
from cashbook import track

FROZEN = datetime.fromisoformat("2026-12-23T20:29:25+08:00")
PROFILE = "arch008-specialized-c275905-v1"
BRIDGE = date.fromisoformat(LAST) + timedelta(days=1)
FIRST_FRIDAY = BRIDGE + timedelta(days=4 - BRIDGE.weekday())
FIRST_SCORE = date(2026, 12, 24)
require(FROZEN.astimezone(ZONE).date() + timedelta(days=1) == FIRST_SCORE and FROZEN.hour < 21, "LATE_FREEZE")


def last_closed(now):
    require(now.tzinfo is not None, "MISSING_ZONE")
    d = now.astimezone(ZONE).date()
    return d - timedelta(days=(d.weekday() - 5) % 7 + 1)


def required_weeks(after, now):
    """A Friday becomes eligible at local midnight on Saturday. Do not infer sessions from weekdays."""
    due = last_closed(now)
    next_day = FIRST_FRIDAY if not after else date.fromisoformat(after) + timedelta(days=7)
    require(next_day >= FIRST_FRIDAY and next_day.weekday() == 4, "BAD_CURSOR")
    return [(next_day + timedelta(days=7 * k)).isoformat() for k in range(0, (due - next_day).days // 7 + 1)]


def terminal_dates(api, days):
    # Consult the exchange session calendar only. A holiday at year-end can move the last tradable date.
    out = set()
    for year in {d[:4] for d in days if d[5:] >= "12-20"}:
        begin, finish = date(int(year), 12, 20), date(int(year), 12, 31)
        cal = list(api.get_trading_calendar(begin, finish).itertuples())
        require([v.date.date() for v in cal] == [begin + timedelta(days=t) for t in range(12)], "INCOMPLETE_DECEMBER")
        last = max(r.date.date() for r in cal if r.trading).isoformat()
        if last in days:
            out.add(days.index(last))
    return out


def fetch(left, end, kind="CLOSED_WEEK"):
    """Re-fetch only the new week and the lookback needed to revalue outstanding projections."""
    pace = src.Pacer()
    prior_from = (date.fromisoformat(left) - timedelta(days=150)).isoformat()
    require(0 <= (date.fromisoformat(end) - date.fromisoformat(left)).days < 110, "OUTSTANDING_TOO_OLD")
    with history(end, kind) as api:
        front = dated(api, prior_from, end)
        days = tuple(front)
        require(days[-1] <= end, "FUTURE_SESSION")
        for d in days:
            if d <= LAST:
                require(all(front[d][p] == prior.lots(p, d)[0] for p in PRODUCTS), "MAP_REVISION")
        lo = sum(d < left for d in days)
        require(lo >= 62, "CONTEXT_SHORT")
        if lo == len(days):
            return dict(series=[], coverage={}, first=None, last=None)
        x = Panel(days, front, lo, len(days), terminal_dates(api, days))
        x.load(api, pace)
        if FIRST_SCORE.isoformat() in days[lo:]:
            prev = days[days.index(FIRST_SCORE.isoformat()) - 1]
            require(datetime.fromisoformat(prev + "T21:00:00+08:00") > FROZEN, "FIRST_SESSION")
    data = projections(x, pace, False)
    # Match the JSON representation before validating any overlapping prior weekly receipts.
    import json

    return json.loads(prior.encode(data))


def pending(entry):
    return any(
        isinstance(path, dict) and path["reason"] == "open"
        for table in entry["events"].values()
        for event in table.values()
        if event
        for path in event["paths"].values()
    )


def reconcile(old, new):
    require(old["day"] == new["day"] and old["events"].keys() == new["events"].keys(), "REVISED_SESSION")
    for p, table in old["events"].items():
        current = new["events"][p]
        require(table.keys() == current.keys(), "REVISED_ELIGIBILITY")
        for key, event in table.items():
            v = current[key]
            if not event or not v:
                require(event == v, "REVISED_SIGNAL")
                continue
            require(
                {k: o for k, o in event.items() if k != "paths"} == {k: o for k, o in v.items() if k != "paths"},
                "REVISED_RISK",
            )
            require(event["paths"].keys() == v["paths"].keys(), "REVISED_CASES")
            for name, path in event["paths"].items():
                new_path = v["paths"][name]
                if isinstance(path, str) or path["reason"] != "open":
                    require(path == new_path, "REVISED_FILLED_PATH")
                    continue
                require(
                    isinstance(new_path, dict)
                    and new_path["start"] == path["start"]
                    and new_path["through"] >= path["through"],
                    "REVISED_POSITION",
                )
                require(new_path["marks"][: len(path["marks"])] == path["marks"], "REVISED_SETTLEMENT")
                require([a[::2] for a in path["costs"]] == [b[::2] for b in new_path["costs"]], "REVISED_CHARGES")


def batch_start(series, left):
    return min([v["day"] for v in series if pending(v)] + [left])


def extend(series, receipt):
    left, end = receipt["from"], receipt["friday"]
    rows = receipt["rows"]
    require(receipt["profile"] == PROFILE and left <= end, "WRONG_PROFILE")
    require(all(v["day"] <= end for v in rows), "FUTURE_EVIDENCE")
    expected = batch_start(series, left)
    split = sum(v["day"] < expected for v in series)
    previous = series[split:]
    current = [v for v in rows if v["day"] < left]
    require([v["day"] for v in previous] == [v["day"] for v in current], "OVERLAP_GAP")
    for a, b in zip(previous, current, strict=True):
        reconcile(a, b)
    merged = series[:split] + rows
    require([v["day"] for v in merged] == sorted({v["day"] for v in merged}), "DUPLICATE_DAY")
    require(all(v["day"] >= FIRST_SCORE.isoformat() for v in merged), "REUSED_HISTORY")
    return merged


def close_week(series, friday, reader=fetch):
    end = date.fromisoformat(friday)
    require(end >= FIRST_FRIDAY and end.weekday() == 4, "WEEK_END")
    left = max(BRIDGE, end - timedelta(days=6)).isoformat()
    start = batch_start(series, left)
    data = reader(start, friday)
    require(all(start <= v["day"] <= friday for v in data["series"]), "SOURCE_RANGE")
    bridge = [v["day"] for v in data["series"] if v["day"] < FIRST_SCORE.isoformat()]
    rows = [v for v in data["series"] if v["day"] >= FIRST_SCORE.isoformat()]
    receipt = dict(
        profile=PROFILE,
        friday=friday,
        rows=rows,
        context=bridge,
        added=[v["day"] for v in rows if v["day"] >= left],
        coverage_including_overlap=data["coverage"],
    )
    receipt["from"] = left
    updated = extend(series, receipt)
    result = track(updated)
    receipt["snapshot"] = result
    return updated, receipt
