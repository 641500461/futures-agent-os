"""Read only the native 300 s + daily feed, one calendar year per worker. No retained price feed."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date
import gc
import resource
import subprocess
import sys
import time

from swing_base import HERE, WORK, PRODUCTS, YEARS, HOLDS, scope, lots, grid, src, read, publish, require
from swing_tape import destination
from swing_paths import Result
from native import batches, idx, schedule
from fine_ledger import thresholds, aggregate, reconstruct, difference

from structure_rules import extract

OUT = WORK / "five-v2"
KEY = {h[0]: h for h in HOLDS}


def yearfile(y):
    return OUT / f"{y}.json.gz"


def contracts(days, lo, hi):
    required = defaultdict(list)
    for i in range(lo, hi):
        for p in PRODUCTS:
            active = lots(p, days[i])[0]
            previous = lots(p, days[i - 1])[0] if i and days[i - 1][:4] == days[i][:4] else None
            if active:
                required[p, active].append(i)
            if previous and previous != active:
                required[p, previous].append(i)
    return required


def read_window(days, lo, hi, bars, plans, counts, throttle):
    last = days[hi - 1]
    date_after = date.fromisoformat(days[hi] if hi < len(days) else "2026-12-22")
    require(date_after > date.fromisoformat(last) and 300 in src.USE["duration_seconds"], "FINE_BOUNDS")
    instruments = contracts(days, lo, hi)
    top = idx(last, 15, 1)
    with src.connection(date_after) as api:
        src.specs(api, {s: p for p, s in instruments})
        for (p, s), active in sorted(instruments.items()):
            left = active[0]
            length = 3 * (hi - left + 4) * {"DCE.lh": 15, "SHFE.au": 37, "SHFE.cu": 31}.get(p, 23)
            require(length <= 10000, "FINE_SIZE")
            window = api.get_kline_serial(s, 300, data_length=length)
            data = src.bars(window, idx(days[max(0, left - 1)]), top, 300)
            full = api.get_kline_serial(s, 86400, data_length=hi - left + 20)
            daily = src.bars(full, idx(days[max(0, left - 15)]), top, 86400)
            counts[p]["subscriptions"] += 2
            for i in active:
                d = days[i]
                primary, minutes = lots(p, d)
                labels = [mark + n for mark in schedule(days, i, minutes) for n in (0, 5, 10)]
                k = int(data[:, 0].searchsorted(labels[0]))
                raw = data[k : k + len(labels)]
                require(raw[:, 0].tolist() == labels, "FIVE_COVERAGE")
                require((raw[:, 2:6] % grid(p, d) == 0).all(), "FINE_PRICE_STEP")
                require((i, s) not in bars[p], "FINE_OVERLAP")
                rows = bars[p][i, s] = raw.tolist()
                stat = counts[p]
                if s != primary:
                    stat["old_month_dates"] += 1
                    stat["old_month_bars"] += len(rows)
                    continue
                stat["dates"] += 1
                stat["bars"] += len(rows)
                valid = [r for r in rows if r[6]]
                stat["zero_volume"] += len(rows) - len(valid)
                daily_check = [
                    valid[0][2],
                    max(t[3] for t in valid),
                    min(t[4] for t in valid),
                    valid[-1][5],
                    sum(t[6] for t in valid),
                    rows[-1][7],
                ]
                m = int(daily[:, 0].searchsorted(idx(d)))
                require(
                    m < len(daily) and daily[m, 0] == idx(d) and daily_check == daily[m, 2:].tolist(), "FINE_DAY_DIFF"
                )
                if i >= 62 + (5 if p == "DCE.lh" else 0) and lots(p, days[i - 1])[0] == s:
                    history = daily[m - 15 : m].tolist()
                    if m >= 15:
                        require([q[0] for q in history] == [idx(x) for x in days[i - 15 : i]], "FINE_ATR_DATES")
                        plans[p][i] = {h: thresholds(p, d, history, h) for h in HOLDS}
            throttle.pace()


def rebuild(p, y, days, bars, settings, stat, throttle):
    dataset = read(destination(p))
    dates = {i: lots(p, d)[0] for i, d in enumerate(days) if d.startswith(str(y))}
    end = max(dates)
    quarters = {(i, s): [aggregate(raw[k : k + 3]) for k in range(0, len(raw), 3)] for (i, s), raw in bars.items()}
    lookup = {d: i for i, d in enumerate(days)}
    deltas = []
    for day, s, f, checks, outcomes in dataset:
        if not day.startswith(str(y)) or not f:
            continue
        i = lookup[day]
        require(dates[i] == s and i in settings, "FINE_MONTH_OR_HISTORY")
        stat["entries"] += 1
        for h, plan in settings[i].items():
            require([plan.budget, plan.funding] == checks[h], "FINE_STRESS_OR_MARGIN")
        for key, expected in outcomes.items():
            h, side, variant = KEY[key[0]], 1 if key[1] == "+" else -1, key[2:]

            def play(series, fine, h=h, side=side, variant=variant, i=i, s=s):
                return reconstruct(p, days, i, end, s, dates, series, settings[i][h], h, side, variant, fine)

            coarse = play(quarters, False)
            actual = play(bars, True)
            reference = expected if isinstance(expected, str) else Result(*expected)
            if coarse != reference:
                fields = [k for k in Result._fields if getattr(coarse, k, None) != getattr(reference, k, None)]
                src.log("reconcile_fault", p, day, key, fields)
                raise ValueError("FINE_AGGREGATION")
            stat["paths"] += 1
            diff = difference(coarse, actual)
            if isinstance(coarse, str):
                stat[coarse] += 1
                continue
            stat["fills"] += 1
            stat["same_exit_reason"] += int(actual.reason == coarse.reason)
            stat["changed_cash"] += int(any(k in diff for k in ("marks", "opening", "closing", "opening2", "closing2")))
            stat["changed_protection"] += int(actual.reason != coarse.reason)
            stat["changed_gap"] += int("gap" in diff)
            stat["changed_thin"] += int("thin" in diff)
            stat["changed_margin"] += int("margin" in diff)
            stat["changed_start"] += int(coarse.start_minute != actual.start_minute)
            stat["later_in_quarter"] += int(coarse.end_minute != actual.end_minute)
            stat["coarse_tie"] += coarse.tie
            stat["fine_tie"] += actual.tie
            if diff:
                deltas.append([day, key, diff])
        if i % 4 == 0:
            throttle.pace()
    return deltas


def structurefile(y):
    return OUT / f"struct-{y}.json.gz"


def prior_inputs(p, year, days):
    position = {d: i for i, d in enumerate(days)}
    # Do not expose a primary decision, bound, return or path to a structural setup.
    earlier = {
        position[d]: None if not f else {k: f[k] for k in ("weekly", "slow", "d20")}
        for d, _, f, _, _ in read(destination(p))
        if d.startswith(str(year))
    }
    require(
        [days[i] for i in earlier] == [d for d in days if d.startswith(str(year)) and lots(p, d)[0]], "STRUCT_CALENDAR"
    )
    return earlier


def validate(y):
    days = scope()
    pace = src.Pacer()
    bars = {p: {} for p in PRODUCTS}
    plans = {p: {} for p in PRODUCTS}
    counts = {p: Counter() for p in PRODUCTS}
    for lo, hi, _, _ in batches():
        if days[lo].startswith(str(y)):
            require(days[hi - 1].startswith(str(y)), "FINE_SPLIT")
            read_window(days, lo, hi, bars, plans, counts, pace)
            gc.collect()
            pace.pace()
            total = sum(s["dates"] for s in counts.values())
            src.log("window", days[lo], days[hi - 1], "checked", total)
            publish(OUT / "progress" / f"{days[hi - 1]}.json", dict(year=y, last=days[hi - 1], verified_days=total))
    changes, local, counters = {}, {}, {}
    for p in PRODUCTS:
        current = bars.pop(p)
        changes[p] = rebuild(p, y, days, current, plans.pop(p), counts[p], pace)
        local[p], counters[p] = extract(p, days, prior_inputs(p, y, days), current, pace)
        del current
        pace.pace()
    publish(structurefile(y), dict(year=y, coverage=counters, receipts=local))
    publish(yearfile(y), dict(year=y, coverage=counts, differences=changes))
    src.log(
        "checked",
        y,
        "paths",
        sum(t["paths"] for t in counts.values()),
        "seconds",
        round(time.monotonic() - pace.wall, 1),
        "peak_mib",
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1048576,
    )


def binding():
    return {
        **{p: src.digest(destination(p)) for p in PRODUCTS},
        **{
            f: src.digest(HERE / f)
            for f in [
                "fine_ledger.py",
                "fine_collect.py",
                "five-minute.json",
                "swing_base.py",
                "native.py",
                "structure_rules.py",
                "structure-plan.json",
                "swing_paths.py",
            ]
        },
        "fee": src.digest(src.RULES),
        "version": src.USE["sdk"],
    }


def collect():
    scope()
    provenance = binding()
    publish(OUT / "input.json", provenance)
    for y in YEARS:
        require(binding() == provenance, "FINE_SOURCE_CHANGED")
        if yearfile(y).exists():
            require(read(yearfile(y))["year"] == read(structurefile(y))["year"] == y, "FINE_RESUME")
            continue
        for attempt in (1, 2):
            part = subprocess.run(
                [sys.executable, "-B", str(HERE / "fine_collect.py"), "--year", str(y)],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=1150,
                check=False,
            )
            for line in part.stdout.splitlines():
                src.log("verify", y, line)
            if part.returncode == 0:
                break
            temporary = any(word in part.stdout for word in ("Timeout", "ConnectionReset", "ConnectionClosed"))
            if not temporary or "denial_or_quota True" in part.stdout or attempt == 2:
                raise ValueError("FINE_STOP")
        require(binding() == provenance and yearfile(y).exists(), "FINE_CHECKPOINT")
        src.log("saved", y)
    src.log("finished_five", len(YEARS))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--year", type=int, choices=YEARS)
    opt = parser.parse_args()
    src.scoped((lambda: validate(opt.year)) if opt.year else collect)
