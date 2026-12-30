"""Explain actual booked costs. Replay a separate tariff sensitivity without altering primary prices or risk gates."""

from __future__ import annotations
import argparse
from next_rules import HERE, BOTH, CF, PLAN, CORE, require, read, publish, source, src, BY_PRODUCT
from next_book import build, view, operate, stats, LAG
from next_eval import PRODUCT, SUMMARY, YEARS
from next_select import SEAL, screen
from protect_labels import content

TABLE = HERE / "cost-attribution.csv"
CF_TABLE = HERE / "cotton-costs.csv"
OUT = HERE / "cost-audit.json"
PERIODS = {
    "discovery": (2021, 2023),
    "check": (2024, 2024),
    "full": (2021, None),
    "recent": (2023, None),
    "late": (2025, None),
}
TARIFF = source.market.costs(CF)[0]
require(TARIFF.today == ("CNY_PER_LOT", 0) and TARIFF.old == TARIFF.start == ("CNY_PER_LOT", 430), "CONFIGURED_FEE")


def discount(u):
    if isinstance(u, str) or len(u["marks"]) != 1:
        return u
    (fees,) = u["costs"]
    require(fees == [430, 430, 430, 430, 2500, 2500, 2], "CF_BOOKED_TARIFF")
    return {**u, "costs": [[fees[0], 0, fees[2], 0, *fees[4:]]]}


def discounted(t, keys):
    q = view(t, keys)
    require(all(v.p == CF for v in q.slots), "ONLY_COTTON")
    q.paths = {v.key: {k: discount(u) for k, u in t.paths[v.key].items()} for v in q.slots}
    q.results = {}
    return q


def amounts(b):
    m = stats(b)
    gross = sum(sum(v[0] for v in o.leg.marks) for o in b.orders)
    fee = sum(o.priced.fee_in + o.priced.fee_out for o in b.orders)
    slip = sum(o.priced.slip_in + o.priced.slip_out for o in b.orders)
    more = sum(o.signal.tick + o.leg.costs[0][5] for o in b.orders)
    require(gross - fee - slip == m["net"], "COST")
    return dict(
        trades=m["trades"],
        net=m["net"],
        gross=gross,
        fee=fee,
        slip=slip,
        ex3=m["ex3"],
        ex1=m["ex1"],
        extra_tick=m["net"] - more,
        dd=m["dd"],
        safe=m["safe"],
        today=sum(o.begin == o.end for o in b.orders),
        positive_years=m["positive_years"],
    )


def driver(a, b):
    if not b["trades"]:
        return "idle"
    if b["gross"] <= 0:
        return "gross_not_positive"
    if a["net"] <= 0:
        return "base_cost"
    if b["net"] <= 0:
        return "stress_cost"
    return "net_positive"


def alternative(t, keys):
    w = discounted(t, keys)

    def simulate(c, year, end=None):
        z = operate(w, c, year, last=end, check=c in (*BOTH, "combined"))
        for o in z.orders:
            if o.begin == o.end:
                require(o.priced.fee_out == 0, "FREE")
        return z

    history = {}
    for name, (year, stop) in PERIODS.items():
        cases = {}
        for c in BOTH:
            b = simulate(c, year, stop)
            cases[c] = amounts(b)
        if name in ("discovery", "check"):
            cases["stress"]["delay"] = {q: sum(simulate(q, year, stop).net) for q in LAG}
        history[name] = cases
    return history


def evaluate(check=False):
    t = build()
    ref = read(SUMMARY)["accounts"]
    early = read(SEAL)["rules"]
    report = {}
    table = []
    zeros = []
    pace = src.Pacer()
    for k, p in PRODUCT.items():
        w = view(t, [k])
        result = report[k] = {"product": p, "ordinary": {}}
        for label, (year, last) in PERIODS.items():
            a, b = (amounts(operate(w, c, year, last=last)) for c in BOTH)
            if last is None:
                require(year in YEARS and b["net"] == ref[k]["baseline"][str(year)]["stress"]["net"], "ARCHIVE")
            elif k in early:
                require(b["net"] == early[k][label]["net"], "PREFIX")
            reason = driver(a, b)
            result["ordinary"][label] = dict(base=a, stress=b, driver=reason)
            table.append(
                dict(
                    name=k,
                    product=p,
                    period=label,
                    driver=reason,
                    base_net=a["net"],
                    base_gross=a["gross"],
                    base_fee=a["fee"],
                    base_slip=a["slip"],
                    **b,
                )
            )
        if p == CF:
            alt = result["discount"] = alternative(t, [k])
            result["failures"] = screen(alt["discovery"]["stress"], alt["check"]["stress"])
            if k in BY_PRODUCT[p]:
                result["combined"] = alternative(t, [CORE[p], k])
            for label, z in alt.items():
                for c, v in z.items():
                    primary = result["ordinary"][label][c]
                    value = 430 * (1 if c == "base" else 2) * primary["today"]
                    zeros.append(
                        dict(
                            name=k,
                            period=label,
                            cost=c,
                            reference=primary["net"],
                            waived=value,
                            rebook=v["net"] - primary["net"] - value,
                            **{f: r for f, r in v.items() if f != "delay"},
                        )
                    )
        pace.pace()
    require(not PLAN["promotion_eligible"], "DIAGNOSTIC")
    publish(OUT, report, check)
    publish(TABLE, content(table), check)
    publish(CF_TABLE, content(zeros), check)
    print("Decomposed", len(table), "periods and", len(zeros), "alternative fee accounts")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
