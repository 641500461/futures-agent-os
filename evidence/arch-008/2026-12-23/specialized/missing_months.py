"""Identify any unavailable secondary session by contract and date, separately from the old-month checks."""

from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from market_scope import HERE, WORK, src, read, publish, history, require, minute
from panel import archive, batches
from swing_tape import labels


def diagnose(x, i, p, s, bars, daily):
    d = x.days[i]
    expected = labels(d, x.width[i, p], x.days[i - 1] if i else None)
    times = bars[:, 0]
    rows = bars[times.searchsorted(expected[0]) : times.searchsorted(expected[-1] + 15)]
    if rows[:, 0].tolist() != list(expected):
        return "INCOMPLETE_15M"
    if minute(d) not in daily:
        return "MISSING_DAILY"
    if not rows[:, 6].any():
        return "ZERO_TRADED_VOLUME"
    return None


def gaps(n, problems, records):
    x = archive(n)
    members = defaultdict(set)
    for (p, s), indices in x.keys().items():
        if p in problems:
            for i in indices:
                if x.primary(i, p) != s:
                    members[p, s].add(i)
    last = x.days[-1]
    pace = src.Pacer()
    items = []
    with history(last, "CLOSED_ARCHIVE") as api:
        src.specs(api, {s: p for p, s in members})
        for (p, s), indices in members.items():
            start = min(indices)
            lower = minute(x.days[max(0, start - 1)])
            top = minute(last, 901)
            length = len(x.days) - start + 4
            bars = src.bars(api.get_kline_serial(s, 900, data_length=length * 37), lower, top, 900)
            daily = src.bars(api.get_kline_serial(s, 86400, data_length=length), lower, top, 86400)
            dates = set(daily[:, 0].tolist())
            for i in sorted(indices):
                reason = diagnose(x, i, p, s, bars, dates)
                if not reason:
                    continue
                role = "later" if x.lo <= i < x.hi and s == x.codes(i, p)[1] else "exit_check"
                d = x.days[i]
                if role == "later":
                    entry = records["series"][i - x.lo]["events"][p]
                    require(not any(k in entry for k in ("curve_pull", "curve_push", "cu_roll")), "INELIGIBLE_SIGNAL")
                items.append(dict(batch=n, product=p, day=d, month=s, role=role, reason=reason))
            pace.pace()
    for p in problems:
        r = records["coverage"][p]
        require(sum(v["product"] == p for v in items) == r["unavailable_session"], "WRONG_SESSION_COUNT")
        require(
            sum(v["product"] == p and v["role"] == "later" for v in items) == r["main_days"] - r["later_days"],
            "WRONG_LATER_COUNT",
        )
    return items


def run(check=False):
    rows = []
    archived = read(HERE / "secondary-coverage.json")["rows"] if check else []
    for n in range(len(batches())):
        record = read(HERE / "receipts" / f"{n:02}.json.gz")
        problems = [p for p, v in record["coverage"].items() if v.get("unavailable_session", 0)]
        if problems:
            if check:
                x = archive(n)
                items = [v for v in archived if v["batch"] == n]
                for p in problems:
                    c = record["coverage"][p]
                    by_role = Counter(v["role"] for v in items if v["product"] == p)
                    require(sum(by_role.values()) == c["unavailable_session"], "UNAVAILABLE_DAY")
                    require(by_role["later"] == c["main_days"] - c["later_days"], "LATER_COUNT")
                for v in items:
                    k = x.days.index(v["day"])
                    p = v["product"]
                    require(p in problems and k in x.keys()[p, v["month"]], "MONTH_MISMATCH")
                    if v["role"] == "later":
                        require(x.codes(k, p)[1] == v["month"] and k < x.hi, "LATER_MONTH")
                        votes = record["series"][k - x.lo]["events"][p]
                        require("curve_pull" not in votes and "curve_push" not in votes, "MISSING_PRICE_VOTE")
                rows.extend(items)
                continue
            local = WORK / "gaps" / f"{n:02}.json"
            if not local.is_file():
                publish(local, gaps(n, problems, record))
            rows.extend(read(local))
    rows.sort(key=lambda v: (v["day"], v["batch"], v["month"]))
    publish(HERE / "secondary-coverage.json", dict(rows=rows, missing_by_role=Counter(v["role"] for v in rows)), check)
    src.log("secondary_coverage", len(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    opt = parser.parse_args()
    src.scoped(lambda: run(opt.check))
