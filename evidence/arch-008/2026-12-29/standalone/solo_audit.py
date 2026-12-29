"""Post-study attribution. Never choose a signal using the diagnostics in this file."""

from __future__ import annotations
from collections import Counter
import argparse
from copy import copy
from solo_rules import DAYS, HERE, BOTH, read, publish, require, src, source
from solo_eval import PRODUCT, RANK, schedule, run, CASH, LAG
from solo_book import build, ONE, account
from protect_labels import content

OUT = HERE / "attribution.json.gz"
PERIOD = {2021: "metrics", 2023: "recent", 2025: "late"}


def ticket(o):
    """Amounts in fen. Exclude any favorable overshoot beyond a 2R take-profit."""
    s, leg = o.signal, o.leg
    i = s.i
    p = s.p
    j = i + o.end - o.begin
    expected = source.prior.dates()[1][p]
    require(o.quantity == 1 and len(leg.carry) == j - i == len(leg.marks) - 1, "QTY")
    require(
        expected[DAYS[i]][0] == s.month and all(expected[DAYS[d]][0] == s.month for d in range(i, j)),
        "ONLY_ORIGINAL_DELIVERY",
    )
    turnover = expected[DAYS[j]][0] != s.month
    roll = leg.reason == "roll"
    changes = []
    for n, (time, amount, room) in enumerate(leg.carry, 1):
        require(leg.start < time <= leg.end and time <= leg.trace[n][-1], "MARK_TIME")
        if time == leg.end:
            marked = leg.marks[n][0]
            # The first five-minute candle can hit a stop or target *after* its open.
            # Only a target filled at a capped favorable gap clips the opening move.
            if leg.reason == "target":
                amount = min(marked, amount)
            elif leg.reason == "stop" and not leg.gap:
                require(marked <= amount, "STOP_AFTER_OPEN")
            else:
                require(marked == amount, "OPEN_EXECUTION")
        changes.append(amount)
    if turnover:
        require(
            o.end > o.begin and leg.end == leg.carry[-1][0] and leg.reason in ("roll", "stop", "target"),
            "OLD_CONTRACT_OPEN",
        )
    require(not roll or turnover, "UNPLANNED_SWITCH")
    gross = sum(a[0] for a in leg.marks)
    fees = o.priced.fee_in + o.priced.fee_out
    slip = o.priced.slip_in + o.priced.slip_out
    require(gross - fees - slip == o.priced.net, "GROSS_TO_NET")
    transition = changes[-1] if turnover else 0
    return dict(
        date=DAYS[i],
        last=DAYS[j],
        month=s.month,
        side=s.side,
        signal=s.k,
        reason=leg.reason,
        switched=turnover,
        roll=roll,
        net=o.priced.net,
        gross=gross,
        fee=fees,
        slip=slip,
        nights=len(changes),
        change=sum(changes),
        favorable=sum(n for n in changes if n > 0),
        unfavorable=sum(n for n in changes if n < 0),
        switch_open=transition,
        pre_switch_net=o.priced.net - transition if turnover else 0,
        budget=o.cap,
        risk=o.risk,
        loss_over=max(0, -o.priced.net - o.cap),
        tick_in=s.tick,
        tick_out=leg.costs[0][5],
    )


def context(tickets):
    def total(key, cond=lambda u: True):
        return sum(g[key] for g in tickets if cond(g))

    net = total("net")
    amount = total("change")
    cost = total("fee") + total("slip")
    pair = total("tick_in") + total("tick_out")
    roll = total("net", lambda u: u["roll"])
    switch = total("net", lambda u: u["switched"])
    same = total("net", lambda u: u["side"] == 1)
    require(
        total("favorable") + total("unfavorable") == amount
        and total("gross") == net + cost
        and total("switch_open") + total("pre_switch_net") == switch,
        "ATTRIBUTION",
    )
    return dict(
        trades=len(tickets),
        net=net,
        positive=sum(g["net"] > 0 for g in tickets),
        gross=net + cost,
        cost=cost,
        roll_trades=total("roll"),
        roll_net=roll,
        no_roll=net - roll,
        switch_trades=total("switched"),
        switch_net=switch,
        switch_open=total("switch_open"),
        pre_switch_net=total("pre_switch_net"),
        long_net=same,
        short_net=net - same,
        favorable=total("favorable"),
        unfavorable=total("unfavorable"),
        gap_net=amount,
        intraday_gross=net + cost - amount,
        remove_favorable=net - total("favorable"),
        remove_all_gaps=net - amount,
        t0=total("net", lambda u: u["nights"] == 0),
        night_count=total("nights"),
        one_more=net - pair,
        extra_ticks_to_zero=round(net / pair, 6) if pair and net > 0 else None,
        breach=sum(g["loss_over"] > 0 for g in tickets),
    )


def concentration(b, rows):
    anchor = b.days[0][:4]
    by_year = {yr: context([r for r in rows if r["date"][:4] == yr]) for yr in b.metric["annual"]}
    years = {k: z["net"] for k, z in by_year.items()}
    require(years == b.metric["annual"] and min(years) == anchor, "YEAR_BOUNDARY")
    best_two = sorted((k for k, v in years.items() if v > 0), key=lambda k: (-years[k], k))[:2]
    months = Counter()
    for d, v in zip(b.days, b.net, strict=True):
        months[d[:7]] += v
    best_month = max(months, key=months.get)
    net = sum(b.net)
    return dict(
        annual=by_year,
        net=net,
        after_two_years=net - sum(years[k] for k in best_two),
        two_years=best_two,
        best_month=best_month if months[best_month] > 0 else None,
        after_month=net - max(0, months[best_month]),
        positive_halves=sum(v > 0 for v in b.metric["halves"].values()),
        halves=b.metric["halves"],
    )


def missed(w, b, c, y):
    """Lose one actual entry at a time, preserving its reservation on that date."""
    paths = []
    for o in b.orders:
        alt = account(w, ONE, c, y, omit=o.signal.key)
        require(alt.flow["miss"] == 1, "MISS_ONE")
        pnl = sum(alt.net)
        paths.append(
            dict(
                day=DAYS[o.signal.i],
                code=o.signal.k,
                missed_net=o.priced.net,
                net=pnl,
                change_other=pnl + o.priced.net - sum(b.net),
                fills=len(alt.orders),
            )
        )
    winners = sorted([o for o in b.orders if o.priced.net > 0], key=lambda v: -v.priced.net)[:3]
    slots = {o.signal.key for o in winners}
    # Reserve the original attempt as usual. A deliberately empty open never releases a same-day slot.
    alternative = copy(w)
    alternative.paths = dict(w.paths)
    alternative.results = {}
    for key in slots:
        alternative.paths[key] = {**w.paths[key], "base": "empty"}
    journal = []
    after = account(alternative, ONE, c, y, journal=journal)
    lost = sum(s.key in slots and code == "empty" for s, *_, code in journal)
    require(not any(o.signal.key in slots for o in after.orders), "MISS_THREE")
    return dict(
        attempts=len(paths),
        positive=sum(d["net"] > 0 for d in paths),
        worst=min((q["net"] for q in paths), default=None),
        best=max((q["net"] for q in paths), default=None),
        drop_n=len(slots),
        blocked=lost,
        without_three=sum(after.net),
        trades=len(after.orders),
        series=paths,
    )


def evaluate(check=False):
    t = build()
    a = schedule(t, read(RANK))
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
