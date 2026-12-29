"""Reconcile all simulated cap overruns and monthly complementarity. Does not generate any new order."""

from __future__ import annotations
import argparse
from reg_rules import HERE, DAYS, BOTH, require, read, publish, src
from reg_book import build, schedule, run, LONGS
from reg_eval import PERIOD, CASH
from reg_compare import OUT as COMPARISONS
from reg_scale import OUT as LOTS
from reg_lots import execute
from next_overlap import stamp
from protect_labels import content

TABLE = HERE / "overruns.csv"
MONTHS = HERE / "losing-months.csv"


def audit(book, account, y, case, method, stats):
    require(sum(book.net) == stats["net"] and len(book.orders) == stats["trades"], "REFERENCE")
    rows = []
    for o in book.orders:
        require(o.risk <= o.cap, "BEFORE")
        if -o.priced.net <= o.cap:
            continue
        s = o.signal
        rows.append(
            dict(
                account=account,
                method=method,
                restart=y,
                case=case,
                trade_day=DAYS[s.i],
                rule=s.k,
                contract=s.month,
                side=s.side,
                quantity=o.quantity,
                entry=stamp(o.leg.start),
                exit=stamp(o.leg.end),
                through=o.leg.through,
                gap=o.leg.gap,
                reason=o.leg.reason,
                planned=o.risk,
                cap=o.cap,
                net=o.priced.net,
                excess=-o.priced.net - o.cap,
            )
        )
    require(len(rows) == stats["breach"], "AFTER")
    return rows


def evaluate(check=False):
    t = build()
    a = schedule(t)
    pace = src.Pacer()
    rows = []
    for method, ref in ((False, CASH), (True, LOTS)):
        for name, by in read(ref)["accounts"].items():
            k, how = name.split(".") if method else (name, "standard")
            for y, period in PERIOD.items():
                for case, metrics in by[period].items():
                    if not metrics["breach"]:
                        continue
                    book = execute(t, a[k, False], how, case, y) if method else run(a, k, case, y)
                    rows.extend(audit(book, k, y, case, how, metrics))
            pace.pace()
    losses = []
    for k, scopes in read(COMPARISONS)["pair"].items():
        for y, cases in scopes.items():
            for c in BOTH:
                values = cases[c]
                negative = [(d, v, n) for d, v, n in values["months"] if v < 0]
                details = values["row"]
                require(
                    len(negative) == details["anchor_loss_months"]
                    and sum(n for d, v, n in negative) == details["on_losses"],
                    "DOWNSIDE",
                )
                for date, base, change in negative:
                    losses.append(
                        dict(
                            rule=k,
                            anchor="AV" if k in LONGS else "FL",
                            restart=int(y),
                            cost=c,
                            month=date,
                            incumbent=base,
                            combined=base + change,
                            change=change,
                        )
                    )
    publish(TABLE, content(rows), check)
    publish(MONTHS, content(losses), check)
    dates = sorted({(z["contract"], z["exit"][:10]) for z in rows if z["case"] != "reverse"})
    print("Independent exit dates excluding reverse placebo", dates, "month checks", len(losses))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
