"""Post-study attribution. Never choose a signal using the diagnostics in this file."""

from __future__ import annotations
import argparse
from next_rules import HERE, BOTH, read, publish, require, src
from next_eval import PRODUCT, schedule, run, CASH, LAG
from next_book import build
from solo_audit import concentration, missed, ticket, context  # noqa:F401
from protect_labels import content

OUT = HERE / "attribution.json.gz"
PERIOD = {2021: "metrics", 2023: "recent", 2025: "late"}


def evaluate(check=False):
    t = build()
    a = schedule(t)
    ref = read(CASH)["accounts"]
    findings = {}
    table = []
    pace = src.Pacer()
    for k in PRODUCT:
        result = findings[k] = {}
        for y, label in PERIOD.items():
            result[str(y)] = {}
            for c in BOTH:
                b = run(a, k, c, y)
                rows = [ticket(o) for o in b.orders]
                metrics = context(rows)
                metrics["double_adverse"] = metrics["net"] + metrics["unfavorable"]
                m = ref[k][label][c]
                require(
                    all(m[j] == metrics[j] for j in ("net", "gross", "trades", "breach", "short_net", "long_net"))
                    and metrics["one_more"] == m["extra_tick_fixed"],
                    "MATCH",
                )
                events = missed(a[k, False], b, c, y)
                detail = concentration(b, rows)
                delays = {q: ref[k][label][q]["net"] for q in LAG}
                result[str(y)][c] = dict(
                    metrics=metrics, concentration=detail, omission=events, orders=rows, delays=delays
                )
                table.append(
                    dict(
                        account=k,
                        product=PRODUCT[k],
                        restart=y,
                        cost_case=c,
                        **metrics,
                        after_two_years=detail["after_two_years"],
                        after_month=detail["after_month"],
                        positive_halves=detail["positive_halves"],
                        worst_if_one_missed=events["worst"],
                        positive_if_one_missed=events["positive"],
                        skip_top_three=events["without_three"],
                        **delays,
                    )
                )
                pace.pace()
    publish(OUT, findings, check)
    publish(HERE / "attribution.csv", content(table), check)
    print("Audited", len(table), "ledgers", sum(v["trades"] for v in table), "single omissions")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
