"""Rebook all prespecified minute delays on both cost schedules. Do not change admission or weekly rules."""

from __future__ import annotations
import argparse
from hp_rules import HERE, DAYS, YEARS, BOTH, CU, read, require, publish, src
from hp_book import build, view, schedule, run, operate, stats
from hp_eval import PERIOD, CASH
from hp_open_source import archive, CLOCKS, applied
from next_overlap import stamp
from protect_labels import content

TABLE = HERE / "minute-delay.csv"
ANNUAL = HERE / "minute-years.csv"
TRADES = HERE / "minute-exits.csv"


def modified(t, d, code, lag):
    w = view(t, [code])
    require(lag in CLOCKS[code][2], "SHOCK")
    w.paths = {}
    w.results = {}
    for s in w.slots:
        require(s.k == code and s.p == CU, "CODE")
        orig = t.paths[s.key]
        r = d.get((s.i, code))
        if not r:
            w.paths[s.key] = orig
        else:
            alt = applied(orig["base"], r[str(lag)])
            w.paths[s.key] = {**orig, "base": alt}
            if not lag:
                require(w.paths[s.key] == orig, "UNCHANGED")
    return w


def moves(one, two, info):
    old = {o.signal.i: o for o in one.orders}
    new = {o.signal.i: o for o in two.orders}
    changes = []
    scheduled = {"night", "calendar"}
    affected = 0
    for i in sorted(old.keys() | new.keys()):
        prior = old.get(i)
        after = new.get(i)
        oldnet = prior.priced.net if prior else 0
        newnet = after.priced.net if after else 0
        if prior and after:
            require(
                prior.signal == after.signal
                and prior.leg.start == after.leg.start
                and prior.quantity == after.quantity == 1,
                "ENTRY",
            )
            if prior.leg.reason not in scheduled:
                require(prior.leg == after.leg and prior.priced == after.priced, "UNRELATED")
                continue
            change = "scheduled" if after.leg.reason in scheduled else "stop"
            require(
                after.leg.reason in scheduled | {"stop"}
                and prior.leg.end <= after.leg.end <= prior.leg.end + info["lag"],
                "DELAY",
            )
            affected += 1
        else:
            change = "lost" if prior else "released"
        s = (prior or after).signal
        changes.append(
            dict(
                **info,
                trade_day=DAYS[i],
                contract=s.month,
                side=s.side,
                action=change,
                planned=stamp(prior.leg.end) if prior else "",
                actual=stamp(after.leg.end) if after else "",
                prior_net=oldnet,
                net=newnet,
                change=newnet - oldnet,
                gap=after.leg.gap if after else None,
            )
        )
    require(sum(row["change"] for row in changes) == sum(two.net) - sum(one.net), "NET")
    return changes, affected


def study(one, two, info):
    a = stats(one)
    b = stats(two)
    fixes, matched = moves(one, two, info)
    years = []
    for y in YEARS:
        if y < info["restart"]:
            continue
        rows = [o for o in two.orders if DAYS[o.signal.i][:4] == str(y)]
        timed = [o for o in rows if o.leg.reason in ("calendar", "night")]
        net = sum(o.priced.net for o in rows)
        prior = a["annual"][str(y)]
        slip = sum(o.leg.costs[0][5] for o in timed)
        require(net == b["annual"][str(y)], "DATE")
        years.append(
            dict(
                **info,
                year=y,
                trades=len(rows),
                scheduled=len(timed),
                prior=prior,
                net=net,
                change=net - prior,
                extra_close_tick=net - slip,
                all_sides_tick=net - sum(o.signal.tick + o.leg.costs[0][5] for o in rows),
            )
        )
    row = dict(
        **info,
        trades=len(two.orders),
        prior_net=a["net"],
        net=b["net"],
        change=b["net"] - a["net"],
        dd=b["dd"],
        prior_dd=a["dd"],
        ex3=b["ex3"],
        positive=b["positive_years"],
        worst_year=min(b["annual"].values()),
        originally_timed=sum(o.leg.reason in ("calendar", "night") for o in one.orders),
        matched=matched,
        stopped=sum(v["action"] == "stop" for v in fixes),
        released=sum(v["action"] == "released" for v in fixes),
        lost=sum(v["action"] == "lost" for v in fixes),
        scheduled=sum(v["scheduled"] for v in years),
        extra_close_tick=sum(v["extra_close_tick"] for v in years),
        all_sides_tick=sum(v["all_sides_tick"] for v in years),
        weakest_plus_tick=min(v["extra_close_tick"] for v in years),
        safe=b["safe"],
    )
    require(
        row["net"] == sum(r["net"] for r in years)
        and (info["lag"] or (one.orders == two.orders and one.net == two.net)),
        "CROSS",
    )
    return row, years, fixes


def evaluate(check=False):
    data = archive()
    t = build()
    a = schedule(t)
    expected = read(CASH)["accounts"]
    pace = src.Pacer()
    rows, calendar, changes = [], [], []
    for k, (_, _, delays) in CLOCKS.items():
        for y, m in PERIOD.items():
            for c in BOTH:
                orig = run(a, k, c, y)
                require(sum(orig.net) == expected[k][m][c]["net"], "REFERENCE")
                for lag in delays:
                    b = operate(modified(t, data, k, lag), c, y, check=True)
                    r, annual, detail = study(orig, b, dict(account=k, restart=y, cost=c, lag=lag))
                    rows.append(r)
                    calendar.extend(annual)
                    changes.extend(detail)
            pace.pace()
    require(len(rows) == 102 and len(calendar) == 408, "COUNT")
    for path, d in ((TABLE, rows), (ANNUAL, calendar), (TRADES, changes)):
        publish(path, content(d), check)
    print("Secondary delay audit", len(rows), len(calendar), len(changes))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
