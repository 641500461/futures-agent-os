"""Count independent opportunities before, during and after admissions. Audit which rejected trades are replaced."""

from __future__ import annotations
import argparse
from collections import Counter
from hp_rules import HERE, YEARS, DAYS, BOTH, CF, CU, PP_RULES, RAW, read, publish, require
from hp_eval import SUMMARY
from hp_book import TRIAL, PRODUCT, build, schedule, run
from protect_labels import content

TABLE = HERE / "entry-funnel.csv"
FILTER = HERE / "pp-filters.csv"
TRACE = HERE / "pp-removed.csv"


def entry_rows(t, a, ref):
    for k in TRIAL:
        root = RAW[k]
        for c in BOTH:
            journal = []
            b = run(a, k, c, journal=journal)
            require(sum(b.net) == ref[k]["baseline"]["2021"][c]["net"], "REFERENCE")
            for year in YEARS:

                def selected(i):
                    return DAYS[i][:4] == str(year)

                raw = sum(selected(i) for i in t.intents[root])
                scheduled = sum(selected(i) for i in t.ready[root])
                blocked = sum(selected(i) for i in t.filtered[k])
                replies = Counter(code for s, *_, code in journal if selected(s.i))
                orders = [o for o in b.orders if selected(o.signal.i)]
                exits = Counter(o.leg.reason for o in orders)
                require(
                    raw >= scheduled == blocked + sum(replies.values())
                    and replies["trades"] == len(orders)
                    and sum(exits.values()) == len(orders)
                    and all(
                        o.side == (o.signal.side if PRODUCT[k] == CU else -1 if PRODUCT[k] == CF else 1) for o in orders
                    ),
                    "ATTRITION",
                )
                kinds = (
                    "target",
                    "time",
                    "roll",
                    "stop",
                    "invalid",
                    "cut",
                    "calendar",
                    "review",
                    "night",
                    "day",
                    "ratchet",
                )
                require(set(exits) <= set(kinds), "CLOCK")
                yield dict(
                    account=k,
                    product=PRODUCT[k],
                    cost=c,
                    year=year,
                    raw=raw,
                    cooldown=raw - scheduled,
                    veto=blocked,
                    submitted=sum(replies.values()),
                    **{
                        r: replies[r]
                        for r in ("held", "budget", "capital", "joint", "competing", "band", "empty", "trades")
                    },
                    **{r: exits[r] for r in kinds},
                    gross=sum(sum(map(sum, o.leg.marks)) for o in orders),
                    net=sum(o.priced.net for o in orders),
                    over_cap=sum(-o.priced.net > o.cap for o in orders),
                )


def tilt(t, a, k, c, after, y):
    before = k
    one = run(a, before, c, y)
    two = run(a, after, c, y)
    veto = t.filtered[after]
    old = {o.signal.i: o for o in one.orders}
    new = {o.signal.i: o for o in two.orders}
    require(
        not (new.keys() & veto) and all(old[i].priced == new[i].priced for i in old.keys() & new.keys()), "VETO_ONLY"
    )
    removed = [o for i, o in old.items() if i in veto]
    actions = []
    for i in sorted(old.keys() ^ new.keys()):
        o = old.get(i) or new[i]
        what = "veto" if i in veto else "lost" if i in old else "released"
        actions.append(
            dict(
                root=k,
                prior=before,
                rule=after,
                restart=y,
                cost=c,
                day=DAYS[i],
                reason=what,
                contract=o.signal.month,
                exit=o.leg.reason,
                pnl=o.priced.net,
                delta=(-1 if i in old else 1) * o.priced.net,
            )
        )
    total = sum(two.net) - sum(one.net)
    isolated = -sum(o.priced.net for o in removed)
    require(
        total == sum(v["delta"] for v in actions)
        and isolated == sum(v["delta"] for v in actions if v["reason"] == "veto"),
        "TOTAL",
    )
    return dict(
        root=k,
        prior=before,
        rule=after,
        restart=y,
        cost=c,
        removed=len(removed),
        avoided_loss=-sum(min(0, o.priced.net) for o in removed),
        missed_profit=sum(max(0, o.priced.net) for o in removed),
        direct=isolated,
        other=total - isolated,
        delta=total,
        affected=len(actions),
    ), actions


def evaluate(check=False):
    t = build()
    a = schedule(t)
    rows = list(entry_rows(t, a, read(SUMMARY)["accounts"]))
    direct = []
    actions = []
    for after, (_, k, gate, _) in PP_RULES.items():
        if gate == "none":
            continue
        for y in (2021, 2023, 2025):
            for c in BOTH:
                v, e = tilt(t, a, k, c, after, y)
                direct.append(v)
                actions.extend(e)
    publish(TABLE, content(rows), check)
    publish(FILTER, content(direct), check)
    publish(TRACE, content(actions), check)
    print("Screen rows", len(rows), "veto effects", len(actions))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
