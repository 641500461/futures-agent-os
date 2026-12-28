"""Prespecified diagnostics after the portfolio and annual-choice rules were frozen."""

from __future__ import annotations

import argparse
from collections import Counter
from types import SimpleNamespace

from five_rules import (
    PRODUCTS,
    PRIORITY,
    PP,
    CU,
    HOG,
    IDEAS,
    HERE,
    TIERS,
    SECONDARY,
    read,
    publish,
    require,
    src,
    prior,
    source,
)
from five_book import accounts, identity, operate, panel, Panel, policy, verified_history
from five_train import frozen
from five_eval import BOTH, MATCH, RESULT
from spread_account import reprice
from focus_sensitivity import adjusted, cost_effect

OUTPUT = HERE / "diagnostic-results.json.gz"


def brief(b):
    return {
        k: b.metric[k]
        for k in ("net", "annual", "trades", "ex3", "dd", "breach", "worst", "gaps", "fee", "slip", "counts")
    }


def failure_set(b):
    """These are destructive attribution checks, never formation-time trading filters."""
    yearly = b.metric["annual"]
    best = min(yearly, key=lambda y: (-yearly[y], y))
    if yearly[best] <= 0:
        best = ""
    months = Counter()
    for t in b.orders:
        if b.days[t.begin][:4] != best:
            months[t.months[0]] += t.priced.net
    bad = sorted((m for m in months if months[m] > 0), key=lambda m: (-months[m], m))[:3]
    return best, {m: months[m] for m in bad}


def delivery(x, rule, case, b):
    y, months = failure_set(b)
    mask = {(d, p) for d in b.days for p in PRODUCTS if d[:4] == y or prior.lots(p, d)[0] in months}
    test = operate(x, rule, case, exclude=mask)
    require(all(test.days[t.begin][:4] != y and t.months[0] not in months for t in test.orders), "DELIVERY")
    direct = b.metric["net"] - b.metric["annual"].get(y, 0) - sum(months.values())
    return dict(year=y, removed=months, direct=direct, resimulated=brief(test))


def matched_limits(a, b):
    def index(book):
        return {(t.months[0], t.side, t.key, t.leg.start, t.leg.end): t.priced.net for t in book.orders}

    left, right = index(a), index(b)
    common = left.keys() & right.keys()
    require(
        len(left) == len(a.orders) and len(right) == len(b.orders) and all(left[k] == right[k] for k in common),
        "BUDGET_OVERLAP",
    )
    plus = sum(right[k] for k in right.keys() - left.keys())
    minus = sum(left[k] for k in left.keys() - right.keys())
    require(plus - minus == b.cash - a.cash, "BUDGET_DIFFERENCE")
    return dict(
        smaller=len(left),
        larger=len(right),
        same=len(common),
        extra=plus,
        missed=minus,
        delta=plus - minus,
        dd_change=b.metric["dd"] - a.metric["dd"],
    )


def ghost(x, anchor, policy_key, case):
    """Attribute only anchor entries. Not a sequential, investable account."""
    count = Counter()
    amounts = Counter()
    flow = []
    for t in anchor.orders:
        d = anchor.days[t.begin]
        event = x.signals[CU][t.begin][policy_key]
        require(event["side"] == t.side and event["months"] == list(t.months) and x.days[t.begin] == d, "ALIGNED")
        limit = source.budget(TIERS[CU], t.before)
        require(limit == t.cap, "ANCHOR_CAPITAL")
        if event["risk"] > limit or event["reserve"] > t.before:
            reason = "budget" if event["risk"] > limit else "capital"
            count["blocked"] += 1
            amounts["blocked"] += t.priced.net
            qty = None
        else:
            leg = SimpleNamespace(**event["paths"]["base"])
            require(leg.start == t.leg.start, "CONTROL_FILL")
            qty = reprice(leg, case).net
            count["matched"] += 1
            amounts["anchor"] += t.priced.net
            amounts["alternate"] += qty
            count["breach"] += int(-qty > limit)
            reason = leg.reason
        if -t.priced.net > limit:
            count["original_over"] += 1
            outcome = "refused" if qty is None else "retained" if -qty > limit else "prevented"
            count[outcome] += 1
            flow.append(dict(day=d, month=t.months[0], original=t.priced.net, alternate=qty, cap=limit, reason=reason))
    require(
        count["matched"] + count["blocked"] == len(anchor.orders)
        and amounts["blocked"] + amounts["anchor"] == anchor.metric["net"]
        and count["original_over"] == count["refused"] + count["retained"] + count["prevented"],
        "GHOST_TOTAL",
    )
    return dict(counts=count, net=amounts, overruns=flow)


def dated(x):
    return Panel(
        x.days,
        {
            p: tuple(
                {k: adjusted(p, d, e) for k, e in a.items()} if a else a
                for d, a in zip(x.days, x.signals[p], strict=True)
            )
            for p in (PP, CU, HOG)
        },
    )


def compare_annual(x, decisions, p, case):
    key = decisions[2024]["choices"][p]["key"]
    same = {p: (key, TIERS[p])} if key else {}
    locked = operate(x, same, case, first=2024)
    annual = operate(x, policy(p, "rolling", decisions), case, first=2024)
    require(
        locked.days == annual.days
        and all(a == b for d, a, b in zip(locked.days, locked.net, annual.net, strict=True) if d[:4] == "2024"),
        "FIRST_YEAR_MATCH",
    )
    return dict(locked=brief(locked), key=key, annual=brief(annual))


def run(check=False):
    require(read(HERE / "diagnostics.json")["scope"].startswith("Extra diagnostics"), "PLAN")
    data = read(RESULT)["accounts"]
    x = panel(verified_history())
    fees = dated(x)
    choices = frozen()
    original = {}
    checks = {}
    pace = src.Pacer()
    for p, name in accounts():
        q = policy(p, name, choices)
        info = checks.setdefault(p, {}).setdefault(name, {})
        for case in BOTH:
            b = operate(x, q, case)
            original[p, name, case] = b
            m = data[p][name]["metrics"][case]
            require(all(m[k] == b.metric[k] for k in MATCH), "ACCOUNT_CONTROL")
            detail = info[case] = dict(delivery=delivery(x, q, case, b))
            if p in (PP, CU, HOG):
                detail["dated"] = cost_effect(p, b, operate(fees, q, case), case)
            if p in PRIORITY:
                detail["minute"] = {str(n): brief(operate(x, q, case, timing="plus" + str(n))) for n in (5, 10)}
        pace.pace()
    compare = {p: {c: compare_annual(x, choices, p, c) for c in BOTH} for p in PRODUCTS}
    tiers = {
        k: {
            c: matched_limits(original[PP, identity(k, TIERS[PP]), c], original[PP, identity(k, SECONDARY[PP]), c])
            for c in BOTH
        }
        for k in IDEAS[PP]
    }
    copper = {}
    for k, (title, rule, style) in IDEAS[CU].items():
        if style != "hold":
            require(rule in ("B0", "B2"), "GHOST_RULE")
            copper[k] = {c: ghost(x, original[CU, identity(rule, TIERS[CU]), c], k, c) for c in BOTH}
    publish(OUTPUT, dict(checks=checks, annual=compare, limits=tiers, copper=copper), check)
    print("Checked", len(original), "costed books,", len(tiers), "PP pairs,", len(copper), "copper controls")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
