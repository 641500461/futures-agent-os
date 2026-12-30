"""Matched-date attribution. No strategy can consume the paired counterfactuals for admission."""

from __future__ import annotations
from collections import Counter
import argparse
from types import SimpleNamespace
from market_scope import PRODUCTS, HERE, NAMES, prior, publish, require
from specialized_eval import archive_series
from specialized_rules import studies
from specialized_tables import NAMES_CASE, money, save_table
from cashbook import Account, Record, price

ARMS = ("rule", "opposite", "long", "short")
CASES = ("base", "stress")


def match(item, minimum):
    if not item:
        return "absent"
    if max(item["risk"], item["reverse_risk"]) > prior.limit(minimum):
        return "budget"
    if max(item["reserve"], item["reverse_reserve"]) > minimum:
        return "capital"
    a, b = (item["paths"][k] for k in ("base", "reverse"))
    if isinstance(a, str) or isinstance(b, str):
        if a == "unresolved" or b == "unresolved":
            return "unresolved"
        require(a == b and a in ("empty", "band"), "DIFFERENT_MATCH")
        return a
    require(a["start"] == b["start"] and "open" not in (a["reason"], b["reason"]), "PAIR_CLOCK")
    return "trades"


def fill(account, i, item, key, reverse, case):
    prefix = "reverse_" if reverse else ""
    sign = -item["side"] if reverse else item["side"]
    leg = SimpleNamespace(**item["paths"]["reverse" if reverse else "base"])
    charge = price(leg, case)
    end = i + len(charge.pnl) - 1
    days = account.days
    require(i <= end < len(days) and leg.through == days[end] and days[i][:4] == days[end][:4], "PAIR_DATE")
    require(not account.orders or i > account.orders[-1].end, "PAIR_OVERLAP")
    cap = prior.limit(account.cash)
    risk, reserve = (item[prefix + k] for k in ("risk", "reserve"))
    require(risk <= cap and reserve <= account.cash, "PAIR_FUNDING")
    account.orders.append(
        Record(
            key,
            sign,
            tuple(item["products"]),
            tuple(item["months"]),
            i,
            end,
            account.cash,
            cap,
            risk,
            reserve,
            leg,
            charge,
            None,
        )
    )
    account.net[i : end + 1] = charge.pnl
    account.cash += charge.net
    return end


def replay(series, p, key, case):
    require(case in CASES, "UNSUPPORTED_CASE")
    days = [r["day"] for r in series]
    require(days == sorted(set(days)) and days, "DIRECTION_SERIES")
    books = {name: Account(days, [0] * len(days)) for name in ARMS}
    busy = -1
    counts = Counter()
    for i, row in enumerate(series):
        if counts["unresolved"]:
            counts["halted"] += 1
            continue
        if i <= busy:
            counts["occupied"] += 1
            continue
        item = row["events"].get(p, {}).get(key)
        status = match(item, min(v.cash for v in books.values()))
        counts[status] += 1
        if status != "trades":
            continue
        sign = item["side"]
        require(sign in (-1, 1), "INVALID_SIDE")
        for name, flip in zip(ARMS, (False, True, sign < 0, sign > 0), strict=True):
            busy = max(busy, fill(books[name], i, item, key, flip, case))
    for book in books.values():
        book.incomplete = bool(counts["unresolved"])
        book.stages.update(counts)
    return books


def reconcile(books, common, log):
    outcomes = {k: books[k].metric for k in ARMS}
    winners = ties = 0
    for base, opp, long, short in zip(*(books[k].orders for k in ARMS), strict=True):
        pair = (base, opp, long, short)
        require(base.side == -opp.side and long.side > 0 and short.side < 0, "SIGN")
        require(len({(t.begin, t.months, t.leg.start) for t in pair}) == 1, "SHARED_TIMESTAMP")
        require(sorted(t.priced.net for t in (base, opp)) == sorted(t.priced.net for t in (long, short)), "COMMON_PNL")
        winners += base.priced.net > opp.priced.net
        ties += base.priced.net == opp.priced.net
        d = books["rule"].days
        log.append(
            [
                *common,
                d[base.begin],
                "/".join(base.months),
                base.side,
                d[base.end],
                d[opp.end],
                *[money(t.priced.net) for t in pair],
            ]
        )
    original = outcomes["rule"]
    require(
        original["net"] + outcomes["opposite"]["net"] == outcomes["long"]["net"] + outcomes["short"]["net"],
        "ZERO_SUM_DIFF",
    )
    left, right = original["long"], original["trades"] - original["long"]
    record = dict(accounts=outcomes, better=winners, equal=ties, both_sides=bool(left and right))
    fields = [
        *common,
        original["trades"],
        left,
        right,
        winners,
        ties,
        *[money(outcomes[k]["net"]) for k in ARMS],
        *[money(original["net"] - outcomes[k]["net"]) for k in ARMS[1:]],
        money(original["ex3"]),
        sum(v > 0 for v in original["annual"].values()),
        money(original["dd"]),
        original["breach"],
        original["incomplete"],
        *[money(original["annual"].get(str(y))) for y in prior.YEARS],
    ]
    return record, fields


def run(check=False):
    data, _ = archive_series()
    items = {}
    log = []
    rows = []
    for p in PRODUCTS:
        items[p] = {}
        for study in studies(p, True):
            results = {}
            for case in CASES:
                books = replay(data, p, study.key, case)
                labels = [NAMES[p], p, study.title, study.key, NAMES_CASE[case]]
                results[case], fields = reconcile(books, labels, log)
                rows.append(fields)
            items[p][study.key] = results
    require(len(rows) == 144, "FULL_DIRECTION_SCOPE")
    publish(HERE / "direction-results.json.gz", items, check)
    tags = "品种 代码 规则 标识 情景".split()
    save_table(
        "direction.csv",
        tags
        + "共同笔数 原方向多 原方向空 原胜反向 持平 同日原方向元 同日反向元 固定多首腿元 固定空首腿元 原减反向元 原减固定多元 原减固定空元 原去前三笔元 原盈利年数 原最大回撤元 原亏损超限 原路径未完成 2021元 2022元 2023元 2024元 2025元 2026至12月21日元".split(),
        rows,
        check,
    )
    save_table(
        "direction-trades.csv",
        tags + "交易日 合约 原首腿方向 原平仓日 反向平仓日 同日原方向元 同日反向元 固定多首腿元 固定空首腿元".split(),
        log,
        check,
    )
    return items


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
