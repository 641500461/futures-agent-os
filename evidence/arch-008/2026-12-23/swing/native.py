"""Read-only local research. Pair closed daily features and lower frames with actual tradable months."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
import argparse
import resource
import time

import numpy as np

from swing_base import FIRST, LAST, MAX_HOLD, WARMUP, YEARS, PRODUCTS, dates, grid, lots, require, src, scope, read
from swing_features import indicators
from swing_rules import cross
from collect import read_panel

WIDTH = 78


def batches():
    days, _ = dates()
    out = []
    for year in YEARS:
        ids = [i for i, d in enumerate(days) if d.startswith(str(year))]
        # Three or four equal windows. Keep K-line subscriptions and peak RAM bounded.
        n = (len(ids) + WIDTH - 1) // WIDTH
        for part in range(n):
            lo = ids[0] + len(ids) * part // n
            hi = ids[0] + len(ids) * (part + 1) // n
            out.append((lo, hi, min(hi + MAX_HOLD, ids[-1] + 1), ids[-1]))
    require([i for a, b, _, _ in out for i in range(a, b)] == list(range(len(days))), "GAP")
    return out


def old_inputs(lo, hi):
    """Prior 14:45 features and current prior-day digest only. No prior simulation outcomes."""
    days, expected = dates()
    start = days[max(0, lo - 1)]
    finish = days[hi - 1]
    seen = {}
    for stage in src.SPLITS:
        for f in sorted((src.OUT / "panels" / stage).glob("*.run.json")):
            log = read(f)
            if log["last"] < start or log["first"] > finish:
                continue
            sections = read_panel(stage, int(f.name.split(".")[0]))
            for p, book in sections.items():
                for day, row in book.items():
                    if not start <= day <= finish:
                        continue
                    require((day, p) not in seen and (row["contract"], row["n"]) == expected[p][day], "MICRO_ID")
                    u = row["x"].get("late")
                    seen[day, p] = (row.get("days_hash"), None if not u else (u["m1"], u["m5"]), row.get("higher"))
    require(len(seen) == sum(start <= d <= finish for group in expected.values() for d in group), "MICRO_MISSING")
    return seen


def idx(day, h=0, m=0):
    return src.minute_id(date.fromisoformat(day), h, m)


def schedule(days, i, count):
    current = idx(days[i])
    bars = list(range(540, 615, 15)) + list(range(630, 690, 15)) + list(range(810, 900, 15))
    require(count >= 225 and count % 15 == 0, "DAY_GRID")
    left = (count - 225) // 15
    require(not left or i > 0, "BEFORE_SCOPE_NIGHT")
    nights = [idx(days[i - 1], 21) + k * 15 for k in range(left)]
    return nights + [current + b for b in bars]


def universe(days, lo, hi, end):
    """Each active date and one exit date on the former month. No forward mapping is fed to the rules."""
    keys = defaultdict(set)
    for p in PRODUCTS:
        for i in range(lo, hi):
            if s := lots(p, days[i])[0]:
                keys[p, s].add(i)
        # Keep the preceding holding through its first roll date for all possible entries in this batch.
        for i in range(max(lo + 1, hi), end):
            prev = lots(p, days[i - 1])[0]
            if not prev or (p, prev) not in keys:
                break
            keys[p, prev].add(i)
            if lots(p, days[i])[0] != prev:
                break
        for i in range(lo + 1, hi):
            prior = lots(p, days[i - 1])[0]
            if prior and prior != lots(p, days[i])[0]:
                keys[p, prior].add(i)
    return keys


def facts(rows):
    """Order excludes zero-volume carry-forward placeholders."""
    valid = [a for a in rows if a[6] > 0]
    require(valid, "NO_LIQUIDITY")
    return (
        valid[0][2],
        max(a[3] for a in valid),
        min(a[4] for a in valid),
        valid[-1][5],
        sum(a[6] for a in valid),
        rows[-1][7],
    )


def slice_history(daily, day):
    k = int(daily[:, 0].searchsorted(idx(day)))
    return daily[max(0, k - 61) : k]


def audit_daily(day, rows, daily, count):
    k = int(daily[:, 0].searchsorted(idx(day)))
    require(k < len(daily) and daily[k, 0] == idx(day), "NO_DAILY")
    fields = facts(rows)
    expected = tuple(int(x) for x in daily[k, 2:])
    count["daily"] += 1
    if fields != expected:
        count["unequal"] += 1
        for label, a, b in zip(("open", "high", "low", "close", "volume", "oi"), fields, expected, strict=True):
            if a != b:
                count["diff_" + label] += 1
        require(fields == expected, "NATIVE_DAILY_MISMATCH")


def chunk(n, *, audit=False):
    days = scope()
    lo, hi, end, year_end = batches()[n]
    pace = src.Pacer()
    keys = universe(days, lo, hi, end)
    micro = old_inputs(lo, hi)
    counts = Counter()
    features = defaultdict(dict)
    data = {}
    start = days[lo]
    last = days[end - 1]
    anchor = date.fromisoformat(days[end] if end < len(days) else "2026-12-22")
    require(FIRST <= start <= last <= LAST and anchor > date.fromisoformat(last), "AFTER")
    src.log("native", n, "entries", start, days[hi - 1], "to", last, "contracts", len(keys))
    with src.connection(anchor) as api:
        src.specs(api, {s: p for p, s in keys})
        pace.pace()
        for (p, s), active in sorted(keys.items()):
            left = min(active)
            # The reader may supply extra history. Filter before parsing features or paths.
            daystart = idx(days[max(0, left - 61)])
            qstart = idx(days[max(0, left - 2)])
            upper = idx(last, 15, 1)
            d = src.bars(api.get_kline_serial(s, 86400, data_length=end - left + 66), daystart, upper, 86400)
            limit = (end - left + 4) * {"DCE.lh": 15, "SHFE.au": 37, "SHFE.cu": 31}.get(p, 23)
            require(limit <= 10000, "NATIVE_LIMIT")
            a = src.bars(api.get_kline_serial(s, 900, data_length=limit), qstart, upper, 900)
            times = a[:, 0]
            counts["subscriptions"] += 2
            for i in sorted(active):
                day = days[i]
                primary, mins = lots(p, day)
                expected = schedule(days, i, mins)
                raw = a[times.searchsorted(expected[0]) : times.searchsorted(expected[-1] + 15)]
                if raw[:, 0].tolist() != expected:
                    src.log("coverage_fault", n, s, day, len(expected), len(raw))
                    raise ValueError("SESSION_SHAPE")
                require(np.all(raw[:, 2:6] % grid(p, day) == 0), "PRICE_GRID")
                rows = raw.tolist()
                data[i, p, s] = rows
                if i >= hi or s != primary:
                    counts["extra_days"] += 1
                    continue
                counts["days"] += 1
                counts["bars"] += len(rows)
                counts["zero_volume"] += sum(r[6] == 0 for r in rows)
                try:
                    audit_daily(day, rows, d, counts)
                except ValueError:
                    src.log("native_fault", n, s, day, dict(counts))
                    raise
                if i < WARMUP + (5 if p == "DCE.lh" else 0):
                    counts["warm"] += 1
                    continue
                if lots(p, days[i - 1])[0] != s:
                    counts["change"] += 1
                    continue
                if i == year_end:
                    counts["end"] += 1
                    continue
                hist = slice_history(d, day)
                digest, _, prior = micro[day, p]
                if not digest or len(hist) != 61:
                    counts["short_daily"] += 1
                    continue
                require(hist[:, 0].tolist() == [idx(t) for t in days[i - 61 : i]], "NONCONTIGUOUS_HISTORY")
                if digest != sha256(hist.astype("<i8", copy=False).tobytes()).hexdigest():
                    src.log("context_fault", day, s)
                    raise ValueError("CONTEXT_DRIFT")
                micro_prev = micro[days[i - 1], p][1]
                hprev = idx(days[i - 1], 13, 30)
                afternoon = a[times.searchsorted(hprev) : times.searchsorted(hprev + 90)].tolist()
                require([v[0] for v in afternoon] == list(range(hprev, hprev + 90, 15)), "PREVIOUS_HOUR")
                if micro_prev is None or min(r[6] for r in afternoon[-4:]) <= 0:
                    counts["thin_prior"] += 1
                    continue
                f, atr, close = indicators(day, hist.tolist(), afternoon, micro_prev)
                for key in ("d3", "d5", "d10", "d20", "d60", "week", "channel", "oi"):
                    require(abs(prior[key] - f[key]) <= 0.00011, "PRIOR_CHECK")
                features[i][p] = (f, atr, close)
                counts["features"] += 1
            pace.pace()
    for fields in features.values():
        cross({p: v[0] for p, v in fields.items()})
    require(
        sum(counts[k] for k in ("features", "warm", "change", "end", "short_daily", "thin_prior")) == counts["days"],
        "SCREEN_TOTAL",
    )
    require(counts["days"] == sum(bool(lots(p, days[i])[0]) for p in PRODUCTS for i in range(lo, hi)), "MISSING")
    src.log("coverage", n, dict(counts))
    if not audit:
        from swing_paths import project

        project(n, days, lo, hi, year_end, features, data, counts, pace)
    pace.pace()
    src.log(
        "finished",
        n,
        "cpu",
        round(time.process_time() - pace.cpu, 1),
        "duration",
        round(time.monotonic() - pace.wall, 1),
        "rss_mib",
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1048576,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("index", type=int)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    src.scoped(lambda: chunk(args.index, audit=args.audit))
