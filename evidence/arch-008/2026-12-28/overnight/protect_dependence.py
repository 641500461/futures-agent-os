"""Post-hoc fragility. Each original entry is individually missed and the shared account runs again."""

from __future__ import annotations

import argparse
from collections import Counter
from protect_rules import HERE, PRODUCTS, PP, CU, NAMES, read, require, publish, src
from protect_book import Panel, panel, operate, summary
from protect_eval import BOTH, STARTS, healthy, verdict
from protect_missed import mask
from protect_diagnostics import match, leg_totals
from protect_cross import FUNDED, SCOPE
from protect_labels import CASES, amount as money, content
from swing_book import stamp

OUTPUT = HERE / "dependence-results.json.gz"
JULY = "2024-07-17"


def members(cash):
    # Group membership uses economics only. It never depends on any deletion outcome or resampled rank.
    off = {c: [] for c in BOTH}
    tags = []
    for n in SCOPE:
        record = dict(metrics=cash["2021"][n], recent=cash["2023"][n], bounds=off, recent_bounds=off)
        if verdict(record)["cost_and_tail"]:
            tags.append(n)
    require(tags and all(t.startswith("SA-") for t in tags), "MEMBERS")
    return tags


def miss(x, p, i, key):
    """An accepted attempt without an opening trade still consumes that day's risk and seat."""
    rows = dict(x.signals)
    seq = list(rows[p])
    entry = seq[i][key]
    require(isinstance(entry["paths"]["base"], dict), "EXPECTED_ORIGINAL_FILL")
    event = {**entry, "paths": {**entry["paths"], "base": "empty"}}
    seq[i] = {**seq[i], key: event}
    rows[p] = tuple(seq)
    return Panel(x.days, rows)


def index(b):
    data = {(*match(t), t.leg.end, t.priced.net) for t in b.orders}
    require(len(data) == len(b.orders), "DISTINCT")
    return data


def earnings(b):
    return {p: leg_totals(t for t in b.orders if p in t.products)["net"] for p in PRODUCTS}


def omitting(x, b, spec, c, y, t, offset):
    p = t.products[0]
    pos = t.begin + offset
    alt = operate(miss(x, p, pos, t.key), spec, c, first=y)
    require(
        alt.flow["empty"] > 0 and all(not (u.begin == t.begin and u.products == t.products) for u in alt.orders), "OMIT"
    )
    m = summary(alt, True)
    return dict(
        when=x.days[pos],
        p=p,
        month=t.months[0],
        entry=t.leg.start,
        exit=t.leg.end,
        original=t.priced.net,
        net=m["net"],
        tail=m["after_both"],
        difference=m["net"] - b.metric["net"],
        drawdown=m["dd"],
        worst_year=min(m["annual"].values()),
        year2024=m["annual"]["2024"],
        trades=m["trades"],
        healthy=healthy(m),
    )


def replay(x, b, spec, c, y, pace):
    offset = len(x.days) - len(b.days)
    rows = []
    for i, t in enumerate(b.orders):
        rows.append(omitting(x, b, spec, c, y, t, offset))
        if pace and i % 10 == 9:
            pace.pace()
    require(rows and len(rows) == b.metric["trades"], "COMPLETE_DELETION")
    chosen = [i for i, r in enumerate(rows) if r["when"] == JULY and r["p"] == CU]
    require(len(chosen) == 1, "COHORT_EVENT")
    skip = operate(mask(x, {CU: {x.days.index(JULY)}}), spec, c, first=y)
    alt = summary(skip, True)
    probe = rows[chosen[0]]
    require(probe["net"] == alt["net"] and probe["tail"] == alt["after_both"], "ELIGIBLE_VERSUS_MISSED")
    weakest = min(range(len(rows)), key=lambda i: rows[i]["net"])
    return dict(
        rows=rows,
        worst=weakest,
        july=chosen[0],
        positive=sum(r["net"] > 0 for r in rows),
        clean=sum(r["net"] > 0 and r["healthy"] for r in rows),
        steady=sum(r["worst_year"] > 0 for r in rows),
        concentrated=sum(r["tail"] <= 0 for r in rows),
    )


def attribution(x, b, spec, c, y):
    other = SCOPE["S2-" + spec.name.split("-", 1)[1]]
    control = operate(x, other, c, first=y)
    sa = earnings(b)
    s2 = earnings(control)
    delta = {p: sa[p] - s2[p] for p in PRODUCTS}
    require(sum(delta.values()) == b.cash - control.cash, "CHANGE")
    journal = []
    for item, prior in ((other, control), (spec, b)):
        signals = []
        ref = operate(x, item, c, first=y, journal=signals)
        require(ref.net == prior.net, "LOG")
        for d, p, k, status, cap, e in signals:
            if p not in (PP, CU) or not "2024-07-08" <= d <= "2024-07-19":
                continue
            fills = [t for t in ref.orders if ref.days[t.begin] == d and p in t.products]
            require(len(fills) == int(status == "trades"), "SIGNAL_STATUS")
            journal.append(
                dict(
                    plan=item.name,
                    day=d,
                    product=p,
                    rule=k,
                    month=e["months"][0],
                    status=status,
                    net=fills[0].priced.net if fills else None,
                    end=ref.days[fills[0].end] if fills else None,
                )
            )
    return dict(gain=sum(delta.values()), changes=delta, original=s2, revised=sa, excerpt=journal)


def export(record, check):
    rows = []
    changes = []
    for y in STARTS:
        for c in BOTH:
            block = record[str(y)][c]
            for key, v in block["members"].items():
                header = {"组合": key, "起点": y, "成本": CASES[c]}
                for r in v["rows"]:
                    rows.append(
                        {
                            **header,
                            "品种": NAMES[r["p"]],
                            "合约": r["month"],
                            "漏单开仓": stamp(r["entry"]),
                            "原退出": stamp(r["exit"]),
                            "该笔原净额元": money(r["original"]),
                            "重算成交": r["trades"],
                            "重算净额元": money(r["net"]),
                            "与原账户相比元": money(r["difference"]),
                            "最差年度元": money(r["worst_year"]),
                            "重算先去年再去三笔元": money(r["tail"]),
                            "重算回撤元": money(r["drawdown"]),
                            "风险合格": int(r["healthy"]),
                        }
                    )
                a = v["match"]
                for p in PRODUCTS:
                    changes.append(
                        {
                            **header,
                            "成员": NAMES[p],
                            "普通止损组合分项元": money(a["original"][p]),
                            "固定止损组合分项元": money(a["revised"][p]),
                            "该品种净变化元": money(a["changes"][p]),
                            "组合合计净变化元": money(a["gain"]),
                        }
                    )
    publish(HERE / "single-miss.csv", content(rows), check)
    publish(HERE / "pp-seat-effects.csv", content(changes), check)


def evaluate(check=False):
    x = panel()
    cash = read(FUNDED)
    tags = members(cash)
    pace = src.Pacer()
    results = {}
    for y in STARTS:
        for c in BOTH:
            books = {n: operate(x, SCOPE[n], c, first=y) for n in tags}
            sets = [index(b) for b in books.values()]
            core = sorted(set.intersection(*sets))
            universe = set.union(*sets)
            shared = Counter()
            values = Counter()
            for p, _, _, _, _, v in core:
                shared[p] += 1
                values[p] += v
            part = dict(common=core, union=len(universe), counts=shared, net=values, members={})
            for n, b in books.items():
                require(summary(b, True) == cash[str(y)][n][c], "CROSS_CASH")
                part["members"][n] = dict(**replay(x, b, SCOPE[n], c, y, pace), match=attribution(x, b, SCOPE[n], c, y))
                pace.pace()
            results.setdefault(str(y), {})[c] = part
            print("Missed fills", y, c, sum(len(v.orders) for v in books.values()), "common", len(core), flush=True)
    publish(OUTPUT, results, check)
    export(results, check)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    evaluate(a.parse_args().check)
