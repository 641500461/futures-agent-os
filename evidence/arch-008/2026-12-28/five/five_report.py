"""Offline Chinese review pages with every costed fill linked to its dated bar marks."""

from __future__ import annotations

import argparse
from itertools import accumulate

from five_rules import (
    HERE,
    PLAN,
    RUNTIME,
    TIERS,
    ANCHOR,
    PRODUCTS,
    NAMES,
    DAYS,
    old,
    prior,
    market,
    read,
    publish,
    require,
    src,
)
from five_book import accounts, policy, panel, verified_history, identity, POOL, operate, measure
from five_train import frozen
from five_eval import RESULT, BOTH, designated
from five_diagnostics import OUTPUT
from five_common import OUTPUT as LATER
from five_fragility import OUTPUT as FRAGILE
from five_slots import DEST as SLOTS
from five_labels import meta, description, title, MARKETS, CASES, EXITED, FLOW, FAIL, ROLES, facts, low
from five_source import INDEX
from rotation_report import Records
from focus_report import pack, page
from cashbook import price

TEMPLATE = HERE / "five.html.in"
FIELDS = (
    "first last n signals held flow trades wins winrate factor gross net fee slip pct best worst dd dd_pct trough "
    "breach gaps over_cap intraday_over overnight_trades overnights exposed ties thin long_net short_net ex3 "
    "after_year after_both best_year counts annual rolling"
).split()


def compact(b):
    return [low(b, key) for key in ("low", "corrected", "joint")]


def trace(x, t, i):
    p = t.products[0]
    s = x.signals[p][i][t.key]
    leg = t.leg
    require(leg.start == market.minute(DAYS[i], old.entry(s["cut"])) and s["side"] == t.side, "POST_SIGNAL")
    require(
        leg.through == DAYS[i + t.end - t.begin] and len(leg.marks) == len(leg.trace) == t.end - t.begin + 1,
        "END_OF_TRADE",
    )
    points = []
    cash = accumulate(sum(m) for m in leg.marks)
    for (lo, v, hi, u, last), close in zip(leg.trace, cash, strict=True):
        require(leg.start <= min(lo, hi) <= max(lo, hi) <= last <= leg.end and v <= close <= u, "MARK_RANGE")
        points.append([lo, v, hi, u, last, close])
    require(points[-1][4] == leg.end and points[-1][5] == sum(sum(v) for v in leg.marks), "END_MARK")
    costs = {}
    for c in BOTH:
        px = price(leg, c)
        costs[c] = [px.fee_in, px.fee_out, px.slip_in, px.slip_out]
        require(px.net == points[-1][-1] - sum(costs[c]), "COSTED_MARKS")
    return dict(
        symbol=p,
        contract=t.months[0],
        day=i,
        cut=s["cut"],
        start=leg.start,
        end=leg.end,
        side=t.side,
        branch=ROLES[s["branch"]],
        distance=s["distance"],
        buffer=s["buffer"],
        risk=t.risk,
        reserve=t.reserve,
        reason=EXITED[leg.reason],
        gap=leg.gap,
        tie=leg.tie,
        trace=points,
        checks=[
            [stamp, value, EXITED[code] if code else "继续持有"] for stamp, value, code in getattr(leg, "checks", [])
        ],
        costs=costs,
    )


def view(x, q, records, v, c, common):
    b = operate(x, q, c, first=2023 if common else None)
    m = v["recent" if common else "metrics"][c]
    require(measure(b, True) == m, "REPORT_CASH")
    first = len(DAYS) - len(b.days)
    fills = []
    for t in b.orders:
        info = trace(x, t, first + t.begin)
        require(t.priced.net == info["trace"][-1][-1] - sum(info["costs"][c]), "LEDGER_NET")
        fills.append([records.add(info), t.key, t.cap, t.before, t.priced.net])
    require(len(fills) == m["trades"] and sum(row[-1] for row in fills) == m["net"], "REPORT_TRADES")
    return dict(**{k: m[k] for k in FIELDS}, start=first, fills=fills)


def budget(p, n):
    b = meta(p, n)["预算"]
    return b if b != "按品种" or p not in PRODUCTS else f"{TIERS[p] / 10000:.2f}%"


def study(p, x, results, audit, common, missed, picks, pace):
    order = [n for group, n in accounts() if p == group]
    records = Records()
    views = {}
    for tag in order:
        v = results["accounts"][p][tag]
        q = policy(p, tag, picks)
        scenarios = {k: [m["net"], m["trades"], m["breach"], m["dd"]] for k, m in v["metrics"].items()}
        detail = {}
        limits = {}
        for c in BOTH:
            detail[c] = view(x, q, records, v, c, False)
            if tag != "rolling":
                detail["recent_" + c] = view(x, q, records, v, c, True)
            limits[c] = compact(v["bounds"][c])
            limits["recent_" + c] = compact(common["items"][p][tag][c]["bounds"])
        gate = v["gate"]
        views[tag] = dict(
            name=title(p, tag),
            limit=budget(p, tag),
            definition=description(p, tag),
            cases=scenarios,
            economic=gate["strict_economic"],
            full=gate["full"],
            failed=[FAIL[k] for k in gate["failed"]],
            periods=detail,
            bounds=limits,
            diagnostics=audit["checks"][p][tag],
            omitted={
                start: {c: {k: v for k, v in a.items() if k != "trials"} for c, a in uses.items()}
                for start, uses in missed[p][tag].items()
            },
        )
        pace.pace()
    anchor = identity(ANCHOR[p], TIERS[p]) if p in PRODUCTS else "anchor"
    roll = {
        y: dict(
            through=v["through"],
            days=v["days"],
            selection={
                m: dict(
                    key=pick["key"], name=title(m, pick["key"]) if pick["key"] else "空仓", eligible=pick["eligible"]
                )
                for m, pick in v["choices"].items()
                if m in POOL.get(p, (p,))
            },
        )
        for y, v in picks.items()
    }
    return dict(
        order=order,
        ledger=records.entries,
        views=views,
        primary=designated(p),
        anchor=anchor,
        choices=roll,
        fixed=audit["annual"].get(p),
        paired={
            n: {c: [v["net"], *compact(v["bounds"])] for c, v in tests.items()}
            for n, tests in common["items"][p].items()
            if n.startswith("rolling-")
        },
    )


def secondary():
    out = {}
    for p, tags in read(SLOTS).items():
        for tag, starts in tags.items():
            for year, cases in starts.items():
                for case in BOTH:
                    r = cases[case]
                    late = cases["combined" if case == "stress" else "delay"]
                    out.setdefault(p, {}).setdefault(year, {}).setdefault(case, {})[tag] = [
                        r["trades"],
                        r["net"],
                        r["dd"],
                        sum(x > 0 for x in r["annual"].values()),
                        r["after_both"],
                        r["breach"],
                        late["net"],
                        late["breach"],
                        r["missed_low"],
                        low(r["bounds"], "joint"),
                    ]
    return out


def produce(x, results, audit, common, picks, pace):
    coverage = read(INDEX)["coverage"]
    groups = [*PRODUCTS, *POOL]
    missed = read(FRAGILE)
    panels = {p: study(p, x, results, audit, common, missed, picks, pace) for p in groups}
    return dict(
        mode="pure_script",
        secondary=secondary(),
        promotion=False,
        money="integer fen",
        authority="research_only",
        schedule_change=False,
        days=DAYS,
        funds=prior.START,
        groups=groups,
        names=MARKETS,
        labels=CASES,
        flow=FLOW,
        dates=PLAN["first"] + " 至 " + PLAN["last"],
        market={p: dict(**facts(p), coverage=coverage[p]) for p in PRODUCTS},
        data=panels,
    )


def payload(body, p):
    if p:
        return dict(
            **{k: v for k, v in body.items() if k not in ("groups", "data", "market", "secondary")},
            default=p,
            groups=[p],
            market={p: body["market"][p]},
            data={p: body["data"][p]},
        )
    return {**body, "default": PRODUCTS[0]}


def run(check=False, preview=False):
    root = RUNTIME / "html" if preview else HERE
    template = TEMPLATE.read_text(encoding="utf-8")
    whole = produce(panel(verified_history()), read(RESULT), read(OUTPUT), read(LATER), frozen(), src.Pacer())
    for p in [*PRODUCTS, None]:
        folder = root / "products" if p else root
        title = (NAMES[p] + "策略复核") if p else "五个品种的策略复核"
        dest = folder / (p + "-report.html" if p else "report.html")
        data = payload(whole, p)
        page(template, dest, title, data, check)
        publish(folder / ((p or "overview") + "-result.json"), (pack(data) + "\n").encode("utf-8"), check)
        print(
            dest.name,
            len(data["data"]),
            sum(len(q["ledger"]) for q in data["data"].values()),
            "distinct dated trade paths",
            flush=True,
        )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--preview", action="store_true")
    cfg = ap.parse_args()
    run(cfg.check, cfg.preview)
