"""Single-slot sensitivity. Enumerate all priorities, with no knowledge of subsequent fills in selection."""

from __future__ import annotations

import argparse
from statistics import median
from itertools import permutations
from types import SimpleNamespace
from focus_rules import HOG, PP, CU, PRODUCTS, DAYS, HERE, KEYS, require, read, source
from focus_eval import RESULT, CASES, BOTH, POST, OFFSET, concentration, curve, economic, DESIGN
from focus_rules import publish, src, YEARS, market
from focus_walk import panel, load_until
from spread_stability import file_buffer
from spread_labels import amount, weakest
from focus_tables import CASES_ZH, COST
from focus_tables import selected
from spread_account import scenario, reprice, operate
from spread_statistics import synchronized
from spread_eval import validate_book
from cashbook import Account, Record

PLAN = read(HERE / "shared.json")
OUTPUT = HERE / "shared.json.gz"
ORDERS = tuple(permutations(PRODUCTS))
GROUPS = tuple(PLAN["sets"])
FAMILY = DESIGN["family"] + len(ORDERS) * len(GROUPS)
require(FAMILY == 147 and GROUPS == ("parent", "anchor", "walk"), "SUPPLEMENT")
NAMES = dict(parent="宽条件", anchor="重点规则", walk="年度重选")
CODES = {HOG: "LH", PP: "PP", CU: "CU"}


def policies(scores):
    sets = {"walk": {p: selected(scores[p]) for p in PRODUCTS}}
    for name in ("parent", "anchor"):
        sets[name] = {}
        for p, text in zip(PRODUCTS, PLAN["sets"][name], strict=True):
            key, token = text.split("-")
            require(key in KEYS[p], "SET")
            sets[name][p] = {y: (key, int(token)) for y in POST}
    return sets


def decide(inputs, cash):
    """Each tuple contains only the product, rule, risk, reserve and budget tier."""
    for p, key, risk, reserve, tier in inputs:
        cap = source.budget(tier, cash)
        if risk <= cap and reserve <= cash:
            return p, key, cap
    return None


def proposals(x, choices):
    rows = []
    for i in range(OFFSET, len(DAYS)):
        day = DAYS[i]
        available = {}
        for p in PRODUCTS:
            plan = choices[p][int(day[:4])]
            if not plan:
                continue
            key, tier = plan
            e = x[p].tables[key][i]
            if e:
                require(e["products"] == [p], "MARKET")
                available[p] = ((p, key, e["risk"], e["reserve"], tier), e)
        rows.append(available)
    return rows


def simulate(rows, order, case):
    clock = DAYS[OFFSET:]
    require(len(rows) == len(clock) and case in CASES and len(order) == len(set(order)), "POOL")
    acc = Account(clock, [0] * len(clock))
    busy = -1
    collision = 0
    for i, daily in enumerate(rows):
        if i <= busy:
            acc.stages["occupied"] += 1
            continue
        plans = [daily[p][0] for p in order if p in daily]
        chosen = decide(plans, acc.cash)
        if not chosen:
            acc.stages["rejected" if plans else "idle"] += 1
            continue
        p, key, cap = chosen
        collision += int(sum(decide([record], acc.cash) is not None for record in plans) > 1)
        event = daily[p][1]
        raw = event["paths"][scenario(case)]
        if isinstance(raw, str):
            require(raw in ("band", "empty"), "SHARED_OPEN")
            acc.stages[raw] += 1
            continue
        leg = SimpleNamespace(**raw)
        priced = reprice(leg, case)
        busy = i + len(priced.pnl) - 1
        require(busy < len(clock) and leg.through == clock[busy] and clock[i][:4] == clock[busy][:4], "SHARED_STAMP")
        side = event["side"] * (-1 if case == "reverse" else 1)
        acc.orders.append(
            Record(
                key,
                side,
                (p,),
                tuple(event["months"]),
                i,
                busy,
                acc.cash,
                cap,
                event["risk"],
                event["reserve"],
                leg,
                priced,
                None,
            )
        )
        acc.stages["trades"] += 1
        acc.net[i : busy + 1] = priced.pnl
        acc.cash += priced.net
    validate_book(acc, case)
    return acc, collision


def pool(book, ties, case):
    out = dict(book.metric, conflict=ties)
    if case in BOTH:
        out.update(concentration(book))
        out["contribution"] = {p: sum(t.priced.net for t in book.orders if p in t.products) for p in PRODUCTS}
        require(sum(out["contribution"].values()) == out["net"], "POOLED_PNL")
    return out


def run_books(rows, order):
    value = dict(key="walk", metrics={}, permutation=list(order))
    series = []
    for case in CASES:
        book, ties = simulate(rows, order, case)
        m = pool(book, ties, case)
        if case in BOTH:
            m["excluding"] = {
                p: simulate(rows, tuple(q for q in order if q != p), case)[0].metric["net"] for p in order
            }
        if case == "base":
            series = curve(book)
        value["metrics"][case] = m
    return value, series


def score(history, scores, pace):
    panels = {p: panel(history, p) for p in PRODUCTS}
    tests = {}
    net = {}
    for name, choices in policies(scores).items():
        trial = proposals(panels, choices)
        for p in PRODUCTS:
            for case in BOTH:
                single = simulate(trial, (p,), case)[0]
                own = operate(panels[p], case, policy=choices[p])
                require(single.net == own.net and single.metric["trades"] == own.metric["trades"], "MARKET_CONTROL")
        for order in ORDERS:
            code = name + "-" + "-".join(CODES[p] for p in order)
            tests[code], path = run_books(trial, order)
            tests[code]["set"] = name
            if sum(path) > 0:
                net[code] = path
            if pace:
                pace.pace()
    stats = [synchronized(net, w, DESIGN["draws"], FAMILY, DESIGN["wider"], pace=pace) for w in DESIGN["widths"]]
    for code, r in tests.items():
        r["blocks"] = [s[code] for s in stats] if code in net else []
        r["grade"] = economic(r, r["blocks"])
    return tests


def tables(results, check):
    a, w = file_buffer(
        "组合 优先序列 成本 成交笔数 同日多项可选 净额元 收益率% 回撤元 回撤% 胜率% 盈利因子 超限 基础校正下界元 通过 2023元 2024元 2025元 2026元"
    )
    b, detail = file_buffer(
        "组合 优先序列 成本 品种 直接贡献元 减贡献后元 排除后重算元 最差252日元 去最高年份元 去前三笔元 同时剔除元"
    )
    for tag, r in results.items():
        common = [NAMES[r["set"]], " ".join(tag.split("-")[1:])]
        for case in CASES:
            m = r["metrics"][case]
            w.writerow(
                [
                    *common,
                    CASES_ZH[case],
                    m["trades"],
                    m["conflict"],
                    amount(m["net"]),
                    m["pct"],
                    amount(m["dd"]),
                    m["dd_pct"],
                    m["winrate"],
                    m["factor"],
                    m["breach"],
                    amount(weakest(r, "corrected")) if case == "base" else "",
                    int(r["grade"]["passes"]) if case == "base" else "",
                    *[amount(m["annual"][str(y)]) for y in POST],
                ]
            )
            if case in BOTH:
                for p in PRODUCTS:
                    direct = m["contribution"][p]
                    detail.writerow(
                        [
                            *common,
                            COST[case],
                            market.NAMES[p],
                            *[
                                amount(v)
                                for v in (
                                    direct,
                                    m["net"] - direct,
                                    m["excluding"][p],
                                    m["rolling"]["weakest"],
                                    m["after_year"],
                                    m["ex3"],
                                    m["after_both"],
                                )
                            ],
                        ]
                    )
    publish(HERE / "shared.csv", a.getvalue().encode("utf-8-sig"), check)
    publish(HERE / "shared-detail.csv", b.getvalue().encode("utf-8-sig"), check)


def run(check=False):
    history = load_until(YEARS[-1] + 1)
    results = score(history, read(RESULT)["products"], src.Pacer())
    ranges = {}
    for name in GROUPS:
        rows = [x for x in results.values() if x["set"] == name]
        r = {"passed": all(x["grade"]["passes"] for x in rows)}
        for case in BOTH:
            values = [x["metrics"][case]["net"] for x in rows]
            require(len(values) == 6, "ORDERS")
            r[case] = [min(values), median(values), max(values)]
        ranges[name] = r
    print(ranges)
    publish(OUTPUT, dict(ranges=ranges, books=results), check)
    tables(results, check)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
