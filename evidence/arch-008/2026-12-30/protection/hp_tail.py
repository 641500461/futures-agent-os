"""Reconcile all simulated cap overruns and monthly complementarity. Does not generate any new order."""

from __future__ import annotations
import argparse
from hp_rules import HERE, LONGS, BOTH, require, read, publish, src
from hp_book import build, schedule, run
from hp_eval import PERIOD, CASH
from hp_compare import OUT as COMPARISONS
from reg_tail import audit
from protect_labels import content

TABLE = HERE / "overruns.csv"
MONTHS = HERE / "losing-months.csv"


def evaluate(check=False):
    t = build()
    a = schedule(t)
    pace = src.Pacer()
    rows = []
    for k, by in read(CASH)["accounts"].items():
        for y, period in PERIOD.items():
            for case, metrics in by[period].items():
                if metrics["breach"]:
                    rows.extend(audit(run(a, k, case, y), k, y, case, "standard", metrics))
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
    header = (
        "account,method,restart,case,trade_day,rule,contract,side,quantity,entry,exit,through,gap,"
        "reason,planned,cap,net,excess\n"
    ).encode("utf-8-sig")
    publish(TABLE, content(rows) if rows else header, check)
    publish(MONTHS, content(losses), check)
    dates = sorted({(z["contract"], z["exit"][:10]) for z in rows if z["case"] != "reverse"})
    print("Independent exit dates excluding reverse placebo", dates, "month checks", len(losses))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
