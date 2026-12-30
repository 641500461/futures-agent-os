"""Secondary attribution, re-running the shared account after eight single / joint changes and their controls."""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import product
from five_rules import PP, CU, PRODUCTS, CASES, HERE, src, require, read, publish
from five_book import POOL, policy, panel, Panel, verified_history, operate, measure
from five_eval import RESULT, BOTH, DESIGN
from five_fragility import offsets, proposals, attempt
from five_labels import content, MARKETS, amount, low
from spread_statistics import synchronized

PLAN = read(HERE / "slot-diagnostics.json")
DEST = HERE / "slot-results.json.gz"
CONTROL = "B2-1500_B0-5000"
JOINT = "PT-1500_CA-5000"


def plans():
    for group, a, b in product(PLAN["portfolios"], PLAN["pp"], PLAN["cu"]):
        q = policy(group, "anchor")
        for p, name in ((PP, a), (CU, b)):
            q[p] = policy(p, name)[p]
        yield group, a + "_" + b, q


def timing(panel):
    # Delay just the two priority markets. Leave every other product at its original time.
    signals = {}
    for p, days in panel.signals.items():
        if p in (PP, CU):
            signals[p] = days
        else:
            signals[p] = tuple(
                {
                    k: {**v, "paths": {"plus5": v["paths"]["base"], "plus10": v["paths"]["base"]}}
                    for k, v in menus.items()
                }
                if menus
                else menus
                for menus in days
            )
    return Panel(panel.days, signals)


def profile(b):
    fields = ("trades", "net", "dd", "breach", "margin_call", "over_cap", "annual", "ex3", "fee", "slip")
    return {k: b.metric[k] for k in fields}


def attribution(b, q):
    values = Counter({p: 0 for p in q})
    counts = Counter({p: 0 for p in q})
    overruns = Counter({p: 0 for p in q})
    for t in b.orders:
        p = t.products[0]
        require(t.key == q[p][0], "EXIT_KEY")
        counts[p] += 1
        values[p] += t.priced.net
        overruns[p] += int(-t.priced.net > t.cap)
    require(sum(values.values()) == b.metric["net"] and sum(overruns.values()) == b.metric["breach"], "ALL_PNL")
    return dict(values=values, counts=counts, overruns=overruns)


def simulate(x, y, ref, pace):
    paths = {year: {} for year in (2021, 2023)}
    results = {}
    for group, name, q in plans():
        out = results.setdefault(group, {}).setdefault(name, {})
        for first, vectors in paths.items():
            events = offsets(proposals(x, q, first))
            casebook = out[str(first)] = {}
            for c in CASES:
                b = operate(x, q, c, first=first)
                info = casebook[c] = dict(**profile(b), **attribution(b, q))
                if name == CONTROL and (first == 2021 or c in BOTH):
                    reference = ref[group]["anchor"]["metrics" if first == 2021 else "recent"][c]
                    require(measure(b, c in BOTH) == reference, "ANCHOR_SHARING")
                if c in BOTH:
                    key = group + "_" + name + "_" + c
                    m = measure(b, True)
                    vectors[key] = b.net
                    missed = [attempt(x, q, c, first, dates) for dates in events]
                    info.update(
                        after_both=m["after_both"],
                        after_year=m["after_year"],
                        missed_low=min(t["net"] for t in missed),
                        missed_over=sum(bool(t["breach"]) for t in missed),
                        missed_all=sum(min(t["annual"].values()) > 0 for t in missed),
                    )
                    for lag in ("plus5", "plus10"):
                        time = operate(y, q, c, first=first, timing=lag)
                        info[lag] = dict(**profile(time), **attribution(time, q))
            pace.pace()
    for first, vectors in paths.items():
        require(len(vectors) == 36 and len({len(z) for z in vectors.values()}) == 1, "SHARED_CASES")
        pos = {k: v for k, v in vectors.items() if sum(v) > 0}
        tests = [
            synchronized(pos, w, DESIGN["draws"], DESIGN["wider"], DESIGN["wider"], pace=pace) for w in DESIGN["widths"]
        ]
        for p, name, _ in plans():
            for c in BOTH:
                k = p + "_" + name + "_" + c
                row = results[p][name][str(first)][c]
                row["bounds"] = (
                    [
                        dict(width=t[k]["width"], low=t[k]["low"], joint=t[k]["joint"], below=t[k]["below"])
                        for t in tests
                    ]
                    if k in pos
                    else []
                )
    return results


def rows(results):
    for p, n, q in plans():
        a, b = n.split("_")
        for first, table in results[p][n].items():
            for c in BOTH:
                m = table[c]
                shift = table["combined" if c == "stress" else "delay"]
                original = results[p][CONTROL][first][c]
                yield {
                    "研究组": MARKETS[p],
                    "聚丙烯": a,
                    "沪铜": b,
                    "起点": first,
                    "成本": "基础" if c == "base" else "加压",
                    "成交": m["trades"],
                    "净额元": amount(m["net"]),
                    "比原规则元": amount(m["net"] - original["net"]),
                    "盈利年": sum(v > 0 for v in m["annual"].values()),
                    "回撤元": amount(m["dd"]),
                    "超预算": m["breach"],
                    "去最好年再去三笔元": amount(m["after_both"]),
                    "单项最低下界元": amount(low(m["bounds"], "low")),
                    "五千项最低下界元": amount(low(m["bounds"], "joint")),
                    "两品种再等5分钟元": amount(m["plus5"]["net"]),
                    "加5分超预算": m["plus5"]["breach"],
                    "两品种再等10分钟元": amount(m["plus10"]["net"]),
                    "加10分超预算": m["plus10"]["breach"],
                    "全组再等15分元": amount(shift["net"]),
                    "加15分超预算": shift["breach"],
                    "漏单最小元": amount(m["missed_low"]),
                    "漏单有超限的次数": m["missed_over"],
                    "漏单仍逐年盈利次数": m["missed_all"],
                    **{MARKETS[t] + "净贡献元": amount(m["values"].get(t)) for t in PRODUCTS},
                }


def run(check=False):
    x = panel(verified_history())
    outcomes = simulate(x, timing(x), read(RESULT)["accounts"], src.Pacer())
    out = list(rows(outcomes))
    require(
        len(out) == 72 and all({CONTROL, JOINT} <= v.keys() for v in outcomes.values()) and set(outcomes) == set(POOL),
        "SECONDARY",
    )
    publish(DEST, outcomes, check)
    publish(HERE / "slot.csv", content(out), check)
    print("Secondary slot histories", len(out), "including original controls", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
