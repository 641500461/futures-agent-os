"""Attribute after-cost outcomes to duration, roll, fees, gap changes and missed orders."""

from __future__ import annotations
from statistics import median
import argparse
from reg_rules import HERE, SPECS, EXITS, CF, PP, BOTH, read, publish, require, src
from reg_book import build, schedule, operate, run, view, TRIAL, MAIN, OVERLAY, SOURCE
from reg_eval import PERIOD, CASH, origin
from next_fees import discount, amounts
from solo_audit import ticket, context, concentration, missed
from protect_labels import content

OUT = HERE / "holding.json.gz"
TABLE = HERE / "holding.csv"
DISCOUNT = HERE / "cotton-costs.csv"
CODES = tuple(k for k in MAIN if k != "original") + tuple(OVERLAY.values())


def duration(code, rows):
    counts = [r["nights"] for r in rows]

    def part(start, end):
        select = [v for v in rows if start <= v["nights"] < end]
        return dict(count=len(select), net=sum(v["net"] for v in select))

    stats = {
        k: part(a, b)
        for k, a, b in (("day", 0, 1), ("few", 1, 5), ("week", 5, 12), ("weeks", 12, 20), ("month", 20, 1000))
    }
    require(sum(v["count"] for v in stats.values()) == len(rows), "BINS")
    if code in TRIAL:
        rule = EXITS[SPECS[SOURCE[code]]["style"]]
        oldest = max(counts, default=0)
        require(oldest <= rule["age"] and all(v["side"] > 0 or SPECS[SOURCE[code]]["p"] != PP for v in rows), "HORIZON")
    return dict(
        buckets=stats,
        mean=round(sum(counts) / len(counts), 3) if counts else None,
        median=median(counts) if counts else None,
        maximum=max(counts, default=None),
        carried=sum(p > 0 for p in counts),
        longest_net=sum(r["net"] for r in rows if r["nights"] >= 12),
    )


def cheaper(t, k, c, y, b):
    w = view(t, [k])
    require(all(v.p == CF for v in w.slots), "CF_ONLY")
    w.paths = {v.key: {name: discount(u) for name, u in t.paths[v.key].items()} for v in w.slots}
    w.results = {}
    other = operate(w, c, y, check=True)
    v = amounts(other)
    require(all(o.priced.fee_out == 0 for o in other.orders if o.begin == o.end), "REMOVED")
    return dict(account=k, restart=y, cost=c, primary=sum(b.net), change=v["net"] - sum(b.net), **v)


def study(b, w, code, c, y, prior):
    rows = [ticket(o) for o in b.orders]
    m = context(rows)
    m["extra_adverse"] = m["net"] + m["unfavorable"]
    require(
        all(prior[f] == m[f] for f in ("net", "gross", "trades", "breach", "long_net", "short_net"))
        and prior["extra_tick_fixed"] == m["one_more"],
        "CROSS",
    )
    h = duration(code, rows)
    d = concentration(b, rows)
    missed_cases = missed(w, b, c, y)
    detail = dict(metrics=m, duration=h, concentration=d, omission=missed_cases, trades=rows)
    values = dict(
        account=code,
        restart=y,
        cost=c,
        total_cost=m["cost"],
        **{field: value for field, value in m.items() if field != "cost"},
        mean_nights=h["mean"],
        median_nights=h["median"],
        max_nights=h["maximum"],
        at_least_twelve_net=h["longest_net"],
        after_two_years=d["after_two_years"],
        after_month=d["after_month"],
        on_missing_one=missed_cases["worst"],
        skip_three=missed_cases["without_three"],
        **{bucket + "_" + field: n for bucket, s in h["buckets"].items() for field, n in s.items()},
    )
    return detail, values


def evaluate(check=False):
    prior = read(CASH)["accounts"]
    t = build()
    a = schedule(t)
    facts = {}
    table = []
    cotton = []
    pace = src.Pacer()
    for k in CODES:
        account = facts[k] = {}
        for y, label in PERIOD.items():
            entries = account[str(y)] = {}
            for c in BOTH:
                b = run(a, k, c, y)
                detail, row = study(b, a[k, False], k, c, y, prior[k][label][c])
                entries[c] = detail
                table.append(row)
                if k == "FL" or (origin(k) in TRIAL and SPECS[SOURCE[origin(k)]]["p"] == CF):
                    cotton.append(cheaper(t, k, c, y, b))
            pace.pace()
    publish(OUT, facts, check)
    publish(TABLE, content(table), check)
    publish(DISCOUNT, content(cotton), check)
    print("Cost diagnostics", len(table), "omissions", sum(r["trades"] for r in table), "CF alternatives", len(cotton))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
