"""Delivery omissions, exact delivery attribution and monthly complementarity, without retuning signals."""

from __future__ import annotations
import argparse
from itertools import product
from collections import defaultdict

from hp_rules import HERE, BOTH, BENCH, FIRST, require, read, publish, src
from hp_book import build, schedule, view, run, operate, stats
from hp_compare import comparisons, OUT as PAIRED
from hp_eval import PERIOD, CASH
from reg_attribute import by_contract, months
from protect_labels import content

PLAN = HERE / "diagnostics.json"
RESULT = HERE / "delivery-summary.csv"
DETAIL = HERE / "deliveries.csv"
MONTHS = HERE / "paired-months.csv"
OMIT = HERE / "remove-delivery.csv"


def rebook(t, a, books, y, c, pace):
    """Omit a listed delivery from orders offered. Preserve the frozen clocks, reprice and rebuild all open seats."""
    changed = {}
    table = []
    for k, book in books.items():
        if k == "original":
            continue
        old = {o.signal.key: o for o in book.orders}
        slots = a[k, False].slots
        for month in sorted({o.signal.month for o in book.orders}):
            kept = [s for s in slots if s.month != month]
            removed = [o for o in book.orders if o.signal.month == month]
            costed = sum(o.priced.net for o in removed)
            w = view(t, events=kept)
            require(all(s.month != month for s in w.slots), "NO_MONTH")
            b = operate(w, c, y)
            metrics = stats(b)
            new = {o.signal.key: o for o in b.orders}
            require(all(u.signal.month != month for u in new.values()), "REMOVED")
            require(all(old[j].priced == new[j].priced for j in old.keys() & new.keys()), "SAME_EXECUTION")
            base = sum(book.net) - costed
            gained = sum(new[j].priced.net for j in new.keys() - old.keys())
            lost = sum(old[j].priced.net for j in old.keys() - new.keys()) - costed
            require(metrics["net"] == base + gained - lost, "CASH")
            changed[k, month] = metrics["net"]
            table.append(
                dict(
                    account=k,
                    restart=y,
                    cost=c,
                    contract=month,
                    scheduled=sum(s.i >= FIRST[y] and s.month == month for s in slots),
                    removed=len(removed),
                    prior=sum(book.net),
                    contribution=costed,
                    fixed_net=base,
                    released=len(new.keys() - old.keys()),
                    forfeited=len(old.keys() - new.keys()) - len(removed),
                    released_net=gained,
                    forfeited_net=lost,
                    after=metrics["net"],
                    trades=metrics["trades"],
                    dd=metrics["dd"],
                    safe=metrics["safe"],
                )
            )
        pace.pace()
    return changed, table


def concentration(ledger, y, c, kind, k, left, right, expected, changed, values):
    info, parts = by_contract(ledger, y, c, kind, k, left, right, expected)
    # A delivery without a realized transaction can still have a blocked or unfilled attempt.
    # Rebuild such a leg in evaluate() before computing the paired difference.
    for p in parts:
        month = p["contract"]
        p["replayed"] = (
            None
            if k == "original"
            else changed.get((right, month), values[right]) - (changed.get((left, month), values[left]) if left else 0)
        )
        p["queue"] = p["replayed"] - p["without"] if p["replayed"] is not None else None
    runs = [p for p in parts if p["replayed"] is not None]
    worst = min(runs, key=lambda v: v["replayed"]) if runs else None
    best = max(runs, key=lambda v: v["replayed"]) if runs else None
    info.update(
        paths=len(runs),
        positive_paths=sum(r["replayed"] > 0 for r in runs),
        worst_omission=worst["contract"] if worst else "",
        minimum=worst["replayed"] if worst else None,
        best_omission=best["contract"] if best else "",
        maximum=best["replayed"] if best else None,
        after_best=next((p["replayed"] for p in runs if p["contract"] == info["best"]), None),
        changed=sum(p["queue"] != 0 for p in runs),
    )
    return info, parts


def evaluate(check=False):
    require(not read(PLAN)["promotion_eligible"], "BOUNDARY")
    t = build()
    a = schedule(t)
    ledger = defaultdict(list)
    paired = read(PAIRED)
    cash = read(CASH)["accounts"]
    summary, detail, impact, removed = [], [], [], []
    pace = src.Pacer()
    compare = list(comparisons())
    for y, c in product(PERIOD, BOTH):
        books = {k: run(a, k, c, y) for k in BENCH}
        values = {k: sum(b.net) for k, b in books.items()}
        for k, b in books.items():
            require(values[k] == cash[k][PERIOD[y]][c]["net"], "REFERENCE")
            ledger[k, y, c] = [dict(month=o.signal.month, net=o.priced.net) for o in b.orders]
        changed, rows = rebook(t, a, books, y, c, pace)
        removed.extend(rows)
        for k in books:
            observation, dates = concentration(ledger, y, c, "account", k, "", k, values[k], changed, values)
            summary.append(observation)
            detail.extend(dates)
        for kind, k, left, right in compare:
            pair = paired[kind][k][str(y)][c]
            v = pair["row"]
            require(values[right] - values[left] == v["delta"], "PAIRED_CASH")
            both = {p["month"] for name in (left, right) for p in ledger[name, y, c]}
            for name in (left, right):
                slots = a[name, False].slots
                offered = {s.month for s in slots if s.i >= FIRST[y]}
                for m in sorted(both & offered):
                    if (name, m) not in changed:
                        w = view(t, events=[s for s in slots if s.month != m])
                        result = operate(w, c, y)
                        # An unfilled first instruction can affect a competing order.
                        changed[name, m] = sum(result.net)
                pace.pace()
            observation, dates = concentration(ledger, y, c, kind, k, left, right, v["delta"], changed, values)
            summary.append(observation)
            detail.extend(dates)
            impact.extend(dict(kind=kind, **r) for r in months(k, y, c, pair))
        print("Omissions", y, c, len(rows), flush=True)
        ledger.clear()
    require(len(summary) == (len(BENCH) + len(compare)) * 6 and len(impact) == len(compare) * 18, "SIZE")
    for path, rows in ((RESULT, summary), (DETAIL, detail), (MONTHS, impact), (OMIT, removed)):
        publish(path, content(rows), check)
    print("Delivery and month diagnostics", len(summary), len(detail), len(impact), len(removed), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
