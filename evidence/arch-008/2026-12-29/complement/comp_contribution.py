"""What the admitted trades earned, what they risked, and what a different allocation could have earned."""

from __future__ import annotations

import argparse
from collections import defaultdict

from comp_rules import HERE, BOTH, STARTS, START, PREV, HOG, PRODUCTS, PRIMARY, ANCHOR, prior, read, publish, require
from quality_book import operate, measure
from protect_diagnostics import fill_change
from protect_labels import content

OUT = HERE / "contribution.json"


def share(a, b):
    return round(a * 100 / b, 6) if b else None


def curve(days, net):
    """Daily close peak to trough. Peak 0 is opening capital; drops start after that close."""
    cash = high = START
    peak = left = right = amount = 0
    numerator = 0
    denominator = START
    for j, change in enumerate(net, 1):
        cash += change
        if cash >= high:
            high = cash
            peak = j
        if high - cash > amount:
            left, right, amount = peak, j, high - cash
        if (high - cash) * denominator > high * numerator:
            numerator, denominator = high - cash, high
    require(amount == -sum(net[left:right]), "DRAWDOWN")
    return dict(
        net=sum(net),
        dd=amount,
        pct=share(numerator, denominator),
        lo=left,
        hi=right,
        peak=days[left - 1] if left else "initial",
        first=days[left] if left < len(days) else None,
        trough=days[right - 1] if right else None,
        worst=min(net),
        best=max(net),
    )


def cashflows(days, orders):
    tape = [0] * len(days)
    for t in orders:
        for j, n in enumerate(t.priced.pnl, t.begin):
            tape[j] += n
    require(sum(tape) == sum(t.priced.net for t in orders), "ATTRIBUTION")
    return tape


def booked(b, p):
    return [t for t in b.orders if t.signal.p == p]


def identity(t):
    return (
        t.signal.key,
        t.months,
        t.side,
        t.quantity,
        t.risk,
        t.reserve,
        t.leg.start,
        t.leg.end,
        t.priced.net,
        tuple(t.priced.pnl),
    )


def unchanged(a, b):
    one = {t.signal.key: identity(t) for t in booked(a, HOG)}
    two = {t.signal.key: identity(t) for t in booked(b, HOG)}
    shared = one.keys() & two.keys()
    return dict(
        before=len(one),
        after=len(two),
        same=sum(one[k] == two[k] for k in shared),
        changed=sum(one[k] != two[k] for k in shared),
        lost=len(one.keys() - two.keys()),
        added=len(two.keys() - one.keys()),
        identical=one == two,
        retained=all(one[k] == two.get(k) for k in one),
        delta=sum(t.priced.net for t in booked(b, HOG)) - sum(t.priced.net for t in booked(a, HOG)),
    )


def totals(orders, marks, main, tail):
    gains = sorted((t.priced.net for t in orders if t.priced.net > 0), reverse=True)
    loss = -sum(min(t.priced.net, 0) for t in orders)
    net = sum(gains) - loss
    require(net == sum(marks), "MARK_SUM")
    return dict(
        trades=len(orders),
        wins=len(gains),
        lots=sum(t.quantity for t in orders),
        net=net,
        gain=sum(gains),
        loss=loss,
        top1=sum(gains[:1]),
        top3=sum(gains[:3]),
        ex1=net - sum(gains[:1]),
        ex3=net - sum(gains[:3]),
        risk=sum(t.risk for t in orders),
        held=sum(t.end - t.begin + 1 for t in orders),
        risk_days=sum(t.risk * (t.end - t.begin + 1) for t in orders),
        capital_days=sum(t.reserve * (t.end - t.begin + 1) for t in orders),
        loss_days=-sum(min(0, v) for v in marks),
        dd_contribution=-sum(marks[main["lo"] : main["hi"]]),
        tail_loss=-sum(marks[j] for j in tail),
        tail_days=sum(bool(marks[j]) for j in tail),
    )


def deletion(b, p, summary):
    rows = [t for t in b.orders if t.signal.p != p]
    gains = sorted((t for t in booked(b, p) if t.priced.net > 0), key=lambda t: -t.priced.net)
    losers = [t for t in booked(b, p) if t.priced.net <= 0]
    unaltered = cashflows(b.days, rows)
    left = cashflows(b.days, rows + losers)

    def reduced():
        # Keep all negative marks and fees. Remove half the net of each winning trade only at its exit.
        marks = b.net.copy()
        for t in gains:
            marks[t.end] -= (t.priced.net + 1) // 2
        return marks

    panels = {
        "exclude_fixed": unaltered,
        "lose_only": left,
        "half_winners": reduced(),
        "remove_best": cashflows(b.days, rows + losers + gains[1:]),
        "remove_three": cashflows(b.days, rows + losers + gains[3:]),
    }
    require(
        sum(panels["exclude_fixed"]) == sum(b.net) - summary["net"]
        and sum(left) == sum(b.net) - summary["gain"]
        and sum(panels["remove_three"]) == sum(b.net) - summary["top3"],
        "REMOVAL",
    )
    return {k: curve(b.days, m) for k, m in panels.items()}


def periods(b, all_marks, rebook, width):
    rows = defaultdict(lambda: dict(hog_count=0, hog=0, others=0, rebook=0, holding=0))
    for i, d in enumerate(b.days):
        row = rows[d[:width]]
        v = all_marks[HOG][i]
        row["hog"] += v
        row["others"] += b.net[i] - v
        row["rebook"] += rebook[i]
    for t in booked(b, HOG):
        rows[b.days[t.begin][:width]]["hog_count"] += 1
        for j in range(t.begin, t.end + 1):
            rows[b.days[j][:width]]["holding"] += 1
    return dict(rows)


def detail(x, name, y, case):
    b = operate(x, name, case, y)
    m = measure(b)
    days = b.days
    main = curve(days, b.net)
    require(m["dd"] == main["dd"] and m["trough"] == main["trough"] and m["dd_pct"] == main["pct"], "DD_CHECK")
    tail = sorted(range(len(days)), key=lambda i: (b.net[i], i))[: (len(days) + 19) // 20]
    require(max(b.net[k] for k in tail) < 0, "DOWN_DAYS")
    total = totals(b.orders, b.net, main, tail)
    products = {}
    marks = {}
    for p in PRODUCTS:
        orders = booked(b, p)
        tape = marks[p] = cashflows(days, orders)
        part = totals(orders, tape, main, tail)
        shares = {k: share(part[k], v) for k, v in total.items() if k not in ("ex1", "ex3", "top1", "top3")}
        other = operate(x, name, case, y, exclude=p)
        require(not booked(other, p), "REMOVED")
        diff = fill_change(b, other)
        parts = deletion(b, p, part)
        parts["rescheduled"] = curve(days, other.net)
        parts["fixed_alone"] = curve(days, tape)
        recovered = parts["rescheduled"]["net"] - parts["exclude_fixed"]["net"]
        products[p] = dict(
            amount=part,
            share=shares,
            scenarios=parts,
            replacement=diff,
            recovered=recovered,
            increment=-diff["delta"],
            rescheduled_trades=len(other.orders),
        )
        require(-diff["delta"] == part["net"] - recovered, "OPPORTUNITY")
        if p == HOG:
            no_hog = other.net
    for k, v in total.items():
        if k not in ("ex1", "ex3", "top1", "top3"):
            require(sum(z["amount"][k] for z in products.values()) == v, "COMPONENT_SUM")
    annual, months = (periods(b, marks, no_hog, n) for n in (4, 7))
    weak = [r for r in months.values() if r["hog"] < 0]
    idle = [r for r in months.values() if not r["holding"]]

    def describe(period):
        a = sum(r["hog"] for r in period)
        z = sum(r["others"] for r in period)
        return dict(
            n=len(period),
            hog=a,
            others=z,
            net=a + z,
            offset=sum(r["others"] > 0 for r in period),
            positive=sum(r["others"] + r["hog"] > 0 for r in period),
        )

    entries = [
        dict(
            day=days[t.begin],
            end=days[t.end],
            month=t.months[0],
            risk=t.risk,
            reserve=t.reserve,
            net=t.priced.net,
            loss_days=-sum(min(0, v) for v in t.priced.pnl),
            hold=t.end - t.begin + 1,
            reason=t.leg.reason,
        )
        for t in booked(b, HOG)
    ]
    return dict(
        total=total,
        main=main,
        tail=[days[i] for i in tail],
        products=products,
        annual=annual,
        months=months,
        weak=describe(weak),
        idle=describe(idle),
        hog=entries,
    )


def evaluate(check=False):
    x = prior.build(verify=True)
    refs = read(PREV / "evaluation.json.gz")["accounts"]
    out = {}
    flat = []
    for y in STARTS:
        for case in BOTH:
            for name in (PRIMARY, ANCHOR):
                v = detail(x, name, y, case)
                m = refs[name]["metrics" if y == 2021 else "recent"][case]
                require(
                    v["total"]["net"] == m["net"]
                    and v["main"]["dd"] == m["dd"]
                    and len(v["annual"]) == len(m["annual"]),
                    "HISTORICAL",
                )
                out[f"{name}/{y}/{case}"] = v
                for p, q in v["products"].items():
                    flat.append(
                        [
                            name,
                            y,
                            case,
                            p,
                            *q["amount"].values(),
                            q["scenarios"]["exclude_fixed"]["net"],
                            q["scenarios"]["rescheduled"]["net"],
                            q["recovered"],
                            q["increment"],
                        ]
                    )
    header = [
        "account",
        "year",
        "cost",
        "market",
        *v["total"],
        "fixed_without",
        "rebook_without",
        "recovered",
        "net_increment",
    ]
    publish(OUT, out, check)
    publish(HERE / "contribution.csv", content([dict(zip(header, row, strict=True)) for row in flat]), check)
    h = out[f"{PRIMARY}/2021/stress"]
    print("Maximum drawdown", h["main"])
    print("Hog", h["products"][HOG]["share"])
    print("Weak", h["weak"], "Idle", h["idle"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
