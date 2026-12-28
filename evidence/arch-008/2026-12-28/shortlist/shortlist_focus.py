"""Investigate concentration in every retained product, across all previously identified controls."""

from __future__ import annotations

import argparse
from types import SimpleNamespace

from shortlist import (
    EQUAL,
    PRIOR,
    ROOT,
    YEARS,
    NAMES,
    archived,
    csv_bytes,
    grid_from,
    identity,
    rank,
    read,
    require,
    rows,
    yuan,
)
from shortlist_history import COSTS, MATCH
from rotation_rules import RULES, fixed, publish
from rotation_eval import replay as single
from rotation_source import history
from rotation_walk import panel
from spread_account import calendar, operate
from spread_collect import assemble
from spread_eval import validate_book
from spread_labels import TITLE
from spread_medium import IDEAS, STOPS, load, replay, timeline
from medium_labels import TITLES, TYPES
from focus_eval import concentration

COST_CASES = {**COSTS, "combined": "延后加压"}


def diagnostics(book, m, original):
    require(all(m[k] == original[k] for k in MATCH), "FOCUS_RECONCILIATION")
    require(not m.get("incomplete") and not m["margin_call"] and not m["over_cap"], "FOCUS_RISK")
    require(sum(book.net) == sum(t.priced.net for t in book.orders) == m["net"], "FOCUS_BOOK")
    a = concentration(SimpleNamespace(metric=m, days=book.days, net=book.net, orders=book.orders))
    roll = a["rolling"]
    if "after_both" in original:
        require(all(a[k] == original[k] for k in a), "CONCENTRATION_MATCH")
    # Removing a year also removes its losses. The two tests need not be nested.
    require(
        a["after_both"] <= a["after_year"] <= m["net"]
        and m["ex3"] <= m["net"]
        and roll["count"] == len(book.days) - 251,
        "REMOVALS",
    )
    require(m["net"] == m["gross"] - m["fee"] - m["slip"] == a["long_net"] + a["short_net"], "AFTER_COST")
    return {
        "笔数": m["trades"],
        "毛额元": yuan(m["gross"]),
        "手续费元": yuan(m["fee"]),
        "滑点元": yuan(m["slip"]),
        "净额元": yuan(m["net"]),
        "日末回撤元": yuan(m["dd"]),
        "实亏超限": m["breach"],
        "去最大三笔元": yuan(m["ex3"]),
        "最好盈利年": a["best_year"] or "",
        "去最好盈利年元": yuan(a["after_year"]),
        "先去年再去三笔元": yuan(a["after_both"]),
        "全期盈利": int(m["net"] > 0),
        "去三笔盈利": int(m["ex3"] > 0),
        "去最好年再去三笔盈利": int(a["after_both"] > 0),
        "近两年均盈利": int(all(m["annual"][str(y)] > 0 for y in YEARS[-2:])),
        "多头元": yuan(a["long_net"]),
        "空头元": yuan(a["short_net"]),
        "252日窗口数": roll["count"],
        "盈利窗口数": roll["positive"],
        "最差窗口元": yuan(roll["weakest"]),
        "最差起": roll["start"],
        "最差止": roll["end"],
    }


def diagnostic_rows(selected, prior):
    raw = history()
    for p in selected:
        x = panel(raw, p)
        for k, t in fixed(p):
            tag = identity(k, t)
            q = prior[p][tag]
            for case, caption in COST_CASES.items():
                book = single(x, p, tag, case)
                yield ("本轮规则", p, tag, RULES[p][k][0], caption, diagnostics(book, book.metric, q["metrics"][case]))
    del raw, x
    medium = read(PRIOR / "medium-accounts.json.gz")["accounts"]
    data = load()
    for p in selected:
        for idea in IDEAS:
            slots = timeline(data, p, idea)
            for stop in STOPS:
                tag = f"{p}/{idea}/{stop}/{EQUAL}"
                for case, caption in COST_CASES.items():
                    run = replay(slots, p, idea, stop, EQUAL, case)
                    v = diagnostics(run.account, run.metric, medium[tag]["metrics"][case])
                    yield ("中期" + TYPES[stop], p, tag, TITLES[idea], caption, v)
    del medium, data, slots
    spread = read(PRIOR / "evaluation.json.gz")["products"]
    raw = assemble(verify=True)
    for p in selected:
        x = calendar(raw, p)
        for k in TITLE:
            if k[0] not in ("Q", "T"):
                continue
            tag = identity(k, EQUAL)
            q = spread[p]["scores"][tag]
            for case, caption in COST_CASES.items():
                book = operate(x, case, k, EQUAL)
                validate_book(book, case)
                kind = "波动收缩" if k.startswith("Q") else "期限结构"
                yield (kind, p, tag, TITLE[k], caption, diagnostics(book, book.metric, q["metrics"][case]))


def paired(sets, cases, criterion):
    return {tag for tag, s in sets.items() if all(s[c][criterion] for c in cases)}


def funnel(recs, selected):
    for p in selected:
        sets = {}
        for r in recs:
            if r["代码"] != p:
                continue
            tag = r["来源"], r["账户"]
            group = sets.setdefault(tag, {})
            require(r["成本"] not in group, "ONE_COST")
            group[r["成本"]] = r
        require(
            len(sets) == len(fixed(p)) + 28 and all(set(v) == set(COST_CASES.values()) for v in sets.values()),
            "FOCUS_SIZE",
        )
        cases = tuple(COSTS.values())
        positive = paired(sets, cases, "全期盈利")
        ex3 = paired(sets, cases, "去三笔盈利")
        both = paired(sets, cases, "去最好年再去三笔盈利")
        all_three = paired(sets, tuple(COST_CASES.values()), "去最好年再去三笔盈利")
        recent = paired(sets, cases, "近两年均盈利")
        require(all_three <= both <= positive and ex3 <= positive, "REMOVAL_TESTS")
        intersection = both & ex3
        yield {
            "品种": NAMES[p],
            "代码": p,
            "固定账户": len(sets),
            "两档均正": len(positive),
            "两档各去三笔均正": len(ex3),
            "两档先去最好年再去三笔均正": len(both),
            "两项剔除均过": len(intersection),
            "再要求近两年各年两档为正": len(intersection & recent),
            "同时要求延后加压也经双重剔除为正": len(intersection & recent & all_three),
            "双重剔除后两档为正的账户": "、".join(t for kind, t in sorted(both)),
        }


def run(check):
    prior = archived()
    markets = rank(grid_from(prior)).take
    records = [
        {"品种": NAMES[p], "代码": p, "来源": kind, "账户": tag, "规则": desc, "成本": case, **detail}
        for kind, p, tag, desc, case, detail in diagnostic_rows(markets, prior)
    ]
    summaries = list(funnel(records, markets))
    # T1 in the term-structure archive is a different rule from the newer T1.
    lookup = {
        (v["代码"], v.get("类别", "本轮规则"), v.get("原账户", v.get("账户"))): v
        for file in ("rules", "cross-checks")
        for v in rows(ROOT / f"{file}.csv")
        if v["代码"] in markets
    }
    require(len(lookup) * len(COST_CASES) == len(records), "FOCUS_CATALOG")
    for r in records:
        name = r["成本"]
        v = lookup[r["代码"], r["来源"], r["账户"]]
        require(v["延后加压元" if name == "延后加压" else name + "净额元"] == r["净额元"], "FOCUS_TOTALS")
    publish(ROOT / "focus-costs.csv", csv_bytes(records), check)
    publish(ROOT / "focus-summary.csv", csv_bytes(summaries), check)
    print("Reconciled", len(records), "cost paths across", len(lookup), "fixed accounts")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
