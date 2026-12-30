"""Does changing one rule help in losing months and in paired 252-session restarts? Explanation only."""

from __future__ import annotations
import argparse
from collections import Counter
from next_rules import PLAN, HERE, SPECS, CU, FIRST, BOTH, read, require, publish, src
from next_book import view, build, operate, ONE
from next_eval import YEARS, run, schedule
from next_windows import RESULT, COUNT, SIZE
from comp_windows import ledger
from next_compare import OUT as COMPARISON
from quality_book import operate as short_book
from protect_labels import content

OUT = HERE / "paired-restarts.json.gz"
TABLE = HERE / "paired-restarts.csv"


def aligned(before, after):
    a, b = Counter(), Counter()
    require(before.days == after.days, "PAIRED_DAYS")
    for d, left, right in zip(before.days, before.net, after.net, strict=True):
        a[d[:7]] += left
        b[d[:7]] += right
    changes = [(month, x, b[month] - x) for month, x in a.items()]
    down = [v for month, x, v in changes if x < 0]
    delta = sum(b.values()) - sum(a.values())
    return dict(
        delta=delta,
        months=len(changes),
        losing_months=len(down),
        on_losses=sum(down),
        helped=sum(v > 0 for v in down),
        hurt=sum(v < 0 for v in down),
        except_best=delta - max(0, max(d[2] for d in changes)),
        trough=min(d[2] for d in changes),
    ), changes


def paired(u, v):
    require(len(u) == len(v) > 0, "ROLLING_PAIR")
    diff = [b[1] - a[1] for a, b in zip(u, v, strict=True)]
    risk = [b[5] - a[5] for a, b in zip(u, v, strict=True)]
    declines = [d for d, a in zip(diff, u, strict=True) if a[1] < 0]
    both = sum(d > 0 and q <= 0 for d, q in zip(diff, risk, strict=True))
    return dict(
        count=len(diff),
        better=sum(d > 0 for d in diff),
        tied=diff.count(0),
        worse=sum(d < 0 for d in diff),
        shallower=sum(q < 0 for q in risk),
        both=both,
        original_negative=len(declines),
        when_negative=sum(d > 0 for d in declines),
        hurt_negative=sum(d < 0 for d in declines),
        minimum=min(diff),
        maximum=max(diff),
        max_dd_increase=max(risk),
        median=sorted(diff)[len(diff) // 2]
        if len(diff) % 2
        else sum(sorted(diff)[len(diff) // 2 - 1 : len(diff) // 2 + 1]) / 2,
        disjoint=diff[::SIZE],
    )


def evaluate(check=False):
    t = build()
    a = schedule(t)
    paired_ref = read(COMPARISON)["details"]
    rolling = read(RESULT)
    pace = src.Pacer()
    result = {}
    table = []
    for k, spec in SPECS.items():
        p = spec["p"]
        ref = PLAN["anchors"][p]
        w = a[k, False] if p == CU else view(t, [ref, k])
        details = result[k] = {"ref": ref, "by": {}, "combined": None}
        if p == CU:
            current = rolling[k]["ledger"]
        else:
            current = details["combined"] = {c: [] for c in BOTH}
            for i in range(COUNT):
                for c in BOTH:
                    b = short_book(w, ONE, c, span=(i, i + SIZE), audit=False)
                    current[c].append(ledger(b, c)[0])
                if i % 120 == 0:
                    pace.pace()
        for yr in YEARS:
            lo = FIRST[yr]
            year = str(yr)
            group = details["by"][year] = {}
            for c in BOTH:
                base = run(a, ref, c, yr)
                test = operate(w, c, yr, check=True)
                months, dates = aligned(base, test)
                require(months["delta"] == paired_ref[k][year][c]["diff"]["delta"], "MONTHLY")
                stats = paired(rolling[ref]["ledger"][c][lo:], current[c][lo:])
                require(stats["better"] + stats["worse"] + stats["tied"] == stats["count"] == COUNT - lo, "ROLLING")
                group[c] = dict(windows=stats, months=months, monthly=dates)
                table.append(dict(rule=k, ref=ref, restart=yr, case=c, **months, **stats))
        if len(result) % 4 == 0:
            print("Paired", len(result), "of", len(SPECS), flush=True)
    publish(OUT, result, check)
    publish(TABLE, content(table), check)
    print("Paired", len(table), "reports", len(result) * COUNT * len(BOTH), "rolling changes")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
