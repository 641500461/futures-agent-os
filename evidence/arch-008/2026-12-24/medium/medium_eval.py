"""Replay each frozen policy, including its losses, non-fills and costed counterfactuals."""

from __future__ import annotations
import argparse
from collections import Counter
from dataclasses import replace
from medium_source import HERE, PRODUCTS, CASES, DAYS, YEARS, IDEAS, STOPS, START, costs, read, publish, require
from medium_data import load
from medium_book import Policy, run
from medium_choose import frozen
from medium_statistics import WIDTHS, FAMILY, synchronized, gate, compare
from swing_book import price
from swing_paths import Result

OUTPUT = HERE / "evaluation.json.gz"
CONTROL_CASES = ("base", "stress")
CONTROL_NAMES = ("daily", "quick", "daily_quick", "independent")


def audit_book(b, case, budget):
    account = b.account
    full = [0] * len(account.days)
    previous = -1
    cash = START
    for r, (product, _, _, _, _) in zip(account.orders, b.details, strict=True):
        require(previous < r.begin <= r.end and r.before == cash and r.cap == min(cash // 1000, 100000), "ORDER")
        require(0 < r.reserved <= cash and (not budget or r.risk <= r.cap), "ADMISSION")
        previous = r.end
        leg = r.leg
        shocked = case in ("stress", "combined")
        units = 2 if shocked or case == "double" else 1
        scale = costs(product)[2] if shocked else 1
        a, z = (leg.opening2, leg.closing2) if units == 2 else (leg.opening, leg.closing)
        residual = leg.marks.copy()
        residual[0] -= scale * a + units * leg.in_tick
        residual[-1] -= scale * z + units * leg.out_tick
        if case == "thin" and leg.thin:
            residual[-1] -= max(0, sum(residual))
        require(
            r.end - r.begin + 1 == len(residual) and residual == r.priced.pnl and sum(residual) == r.priced.net,
            "DEBITS",
        )
        full[r.begin : r.end + 1] = residual
        cash += sum(residual)
    require(full == account.net and cash == account.cash and cash == START + b.metric["net"], "MARKS")
    return len(b.details)


def trades(b):
    offset = len(DAYS) - len(b.account.days)
    if b.account.days[-1] != DAYS[-1]:
        offset = DAYS.index(b.account.days[0])
    out = []
    for t, (p, stop, fast, regime, key) in zip(b.account.orders, b.details, strict=True):
        leg, c = t.leg, t.priced
        out.append(
            dict(
                p=p,
                stop=stop,
                fast=fast,
                regime=regime,
                rule=t.rule,
                side=t.side,
                contract=t.month,
                begin=offset + t.begin,
                end=offset + t.end,
                entry=leg.start_minute,
                exit=leg.end_minute,
                why=leg.reason,
                before=t.before,
                cap=t.cap,
                risk=t.risk,
                reserve=t.reserved,
                margin=leg.margin,
                gross=sum(leg.marks),
                fee_in=c.fee_in,
                fee_out=c.fee_out,
                slip_in=c.slip_in,
                slip_out=c.slip_out,
                pnl=c.pnl,
                net=c.net,
                gap=leg.gap,
                thin=leg.thin,
                breach=int(-c.net > t.cap),
                path=key,
            )
        )
    return out


def sparse(b):
    pos = DAYS.index(b.account.days[0])
    return [[pos + i, x] for i, x in enumerate(b.account.net) if x]


def matched(data, b):
    # Only the exit clock changes. Any released dates remain idle in this matched-entry check.
    same = better = worse = equal = slow = unchanged = 0
    for t in trades(b):
        frame = data.rows[t["begin"]][t["p"]]
        path = Result(*frame.paths[t["path"][:2] + "fast"])
        require(path.start_minute == t["entry"] and path.end_minute <= t["exit"], "HELD_CLOCK")
        quick = price(t["p"], path, "base")
        require(quick.slip_in == t["slip_in"] and quick.fee_in == t["fee_in"], "SAME_ENTRY")
        same += quick.net
        slow += int(not t["fast"])
        unchanged += int(path.end_minute == t["exit"])
        better += int(t["net"] > quick.net)
        worse += int(t["net"] < quick.net)
        equal += int(t["net"] == quick.net)
    return dict(
        same_fast=same,
        advantage=b.metric["net"] - same,
        better=better,
        worse=worse,
        equal=equal,
        slow=slow,
        unchanged=unchanged,
    )


def execute(data, policy, cases, counts, choices=None):
    d = {}
    for case in cases:
        b = run(data, policy, case, choices)
        counts["debits"] += audit_book(b, case, policy.funded)
        counts["ledgers"] += 1
        d[case] = b
    return d


def evaluate(data, policy, counts, choices=None):
    result = execute(data, policy, CASES, counts, choices)
    base = result["base"]
    stats = {case: v.metric for case, v in result.items()}
    flows = {case: sparse(result[case]) for case in ("base", "stress", "delay")}
    body = dict(
        product=policy.product, stop=policy.stop, idea=policy.idea, metrics=stats, curves=flows, orders=trades(base)
    )
    if choices is not None:
        body["stop"] = "annual"
        body["choices"] = {str(year): v.name if v else None for year, v in choices.items()}
        return body
    controls = {}
    for name in CONTROL_NAMES:
        policy2 = replace(
            policy, daily=name.startswith("daily"), quick=name.endswith("quick"), funded=name != "independent"
        )
        variant = execute(data, policy2, CONTROL_CASES, counts)
        controls[name] = {k: book.metric for k, book in variant.items()}
        if name in ("daily", "quick"):
            flows[name] = sparse(variant["base"])
    body["controls"] = controls
    body["differences"] = {name: compare(base.metric, v["base"]) for name, v in controls.items()}
    body["matched"] = matched(data, base)
    return body


def primary(data, counts):
    books = {}
    for p in (*PRODUCTS, "all"):
        for idea in IDEAS:
            for stop in STOPS:
                policy = Policy(p, idea, stop)
                books[policy.name] = evaluate(data, policy, counts)
        print("books", p, flush=True)
    require(len(books) == FAMILY, "FAMILY")
    return books


def testing(books):
    paths = {}
    for name, item in books.items():
        if item["metrics"]["base"]["net"] > 0:
            path = [0] * len(DAYS)
            for i, v in item["curves"]["base"]:
                path[i] = v
            require(sum(path) == item["metrics"]["base"]["net"], "SERIES")
            paths[name] = path
    bounds = [synchronized(paths, width) for width in WIDTHS]
    for name, item in books.items():
        b = [s[name] for s in bounds] if name in paths else []
        item["bounds"] = b
        item["gate"] = gate(item["metrics"], b)


def controls(data, counts):
    out = {}
    for p in PRODUCTS:
        for stop in STOPS:
            for idea in ("long", "short"):
                plan = Policy(p, idea, stop)
                y = execute(data, plan, CONTROL_CASES, counts)
                out[plan.name] = {k: b.metric for k, b in y.items()}
    return out


def full(check=False):
    d = load()
    require(d.years == YEARS, "FROZEN_SCOPE")
    choices = frozen()
    counts = Counter()
    books = primary(d, counts)
    testing(books)
    annual = {p: evaluate(d, Policy(p, "annual", "hour"), counts, choices[p]) for p in PRODUCTS}
    always = controls(d, counts)
    require(counts["ledgers"] == FAMILY * 18 + 10 * 10 + len(always) * 2, "LEDGER_SIZE")
    publish(OUTPUT, dict(primary=books, annual=annual, controls=always, checks=dict(counts)), check)
    print("checks", dict(counts))


def results():
    return read(OUTPUT)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    full(arg.parse_args().check)
