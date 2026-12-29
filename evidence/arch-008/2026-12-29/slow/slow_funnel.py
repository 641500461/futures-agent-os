"""Funnel and calendar coverage reports, with no post-hoc signal filters."""

from __future__ import annotations
import argparse
from collections import Counter
from slow_rules import DAYS, YEARS, BOTH, GROUP, PP, HERE, require, publish, read, src
from slow_book import TRIAL, FREE, PRODUCT, schedule, run, build, observations
from slow_eval import SUMMARY
from protect_labels import content

STEPS = HERE / "entry-funnel.csv"
REGIMES = HERE / "opportunity-days.csv"


def regimes():
    groups = {(p, y): Counter() for p in GROUP for y in YEARS}
    for n, data in observations(False):
        for row in data["series"]:
            year = int(row["day"][:4])
            for p, r in row["markets"].items():
                a = groups[p, year]
                a["sessions"] += 1
                if isinstance(r, str):
                    a[r] += 1
                    continue
                z = r["z"]
                if z["warm"]:
                    a["long_warm"] += 1
                    continue
                a.update(
                    ready=1,
                    weekly_up=int(z["week"] > 0),
                    weekly_down=int(z["week"] < 0),
                    weekly_flat=int(z["week"] == 0),
                    any_raw=int(bool(r["events"])),
                    raw_count=len(r["events"]),
                )
                if p == PP:
                    a.update(
                        up120=int(z["half"] > 0),
                        either=int(max(z["week"], z["half"]) > 0),
                        joint=int(min(z["week"], z["half"]) > 0),
                        up60=int(z["d60"] > 0),
                    )
    for (p, y), a in groups.items():
        require(
            a["sessions"] == a["warm"] + a["long_warm"] + a["ready"] + a["roll"] + a["end"]
            and a["ready"] == a["weekly_up"] + a["weekly_down"] + a["weekly_flat"],
            "CALENDAR",
        )
        require(p != PP or a["any_raw"] <= a["either"] <= a["ready"], "LONG_WINDOW")
    return groups


def evaluate(check=False):
    t = build()
    a = schedule(t)
    counts = regimes()
    ref = read(SUMMARY)["accounts"]
    coverage = []
    rows = []
    pace = src.Pacer()
    for y in YEARS:
        for p in GROUP:
            group = counts[p, y]
            keys = [k for k in TRIAL if PRODUCT[k] == p]

            def events(code):
                return {v.i for v in t.groups[code] if DAYS[v.i][:4] == str(y)}

            original = [events(FREE[k]) for k in keys]
            submitted = [events(k) for k in keys]
            require(
                sum(map(len, original)) == group["raw_count"] and len(set.union(*original)) == group["any_raw"], "DATES"
            )
            fields = (
                "sessions",
                "warm",
                "long_warm",
                "roll",
                "end",
                "ready",
                "weekly_up",
                "weekly_flat",
                "weekly_down",
                "up120",
                "up60",
                "either",
                "joint",
                "any_raw",
                "raw_count",
            )
            coverage.append(
                dict(
                    product=p,
                    year=y,
                    **{
                        f: group[f] if p == PP or f not in ("up120", "up60", "either", "joint") else None
                        for f in fields
                    },
                    distinct_intent_days=len(set.union(*submitted)),
                    submitted=sum(map(len, submitted)),
                )
            )
    for k in TRIAL:
        for c in BOTH:
            journal = []
            b = run(a, k, c, 2021, journal=journal)
            require(sum(b.net) == ref[k]["baseline"]["2021"][c]["net"], "SAME_BOOK")
            for y in YEARS:
                orders = [o for o in b.orders if DAYS[o.signal.i][:4] == str(y)]
                candidates = [s for s in t.groups[FREE[k]] if DAYS[s.i][:4] == str(y)]
                log = [r for r in journal if DAYS[r[0].i][:4] == str(y)]
                skipped = Counter(r[-1] for r in log if not r[5])
                fields = ("held", "budget", "band", "empty", "capital", "competing", "joint")
                require(
                    sum(skipped.values()) + len(orders) == len(log) <= len(candidates)
                    and not set(skipped) - set(fields),
                    "FILL_COUNT",
                )
                rows.append(
                    dict(
                        account=k,
                        product=PRODUCT[k],
                        cost=c,
                        year=y,
                        ready=counts[PRODUCT[k], y]["ready"],
                        raw=len(candidates),
                        blocked_spacing=len(candidates) - len(log),
                        submitted=len(log),
                        **{f: skipped[f] for f in fields},
                        filled=len(orders),
                        net=sum(o.priced.net for o in orders),
                    )
                )
        pace.pace()
    publish(STEPS, content(rows), check)
    publish(REGIMES, content(coverage), check)
    print("Funnel rows", len(rows), "calendar summaries", len(coverage))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
