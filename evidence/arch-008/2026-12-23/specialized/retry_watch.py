"""Observe all 70 second-attempt policies on the same new dates, independently of primary weekly records."""

from __future__ import annotations

from io import StringIO
import csv
from market_scope import NAMES, PRODUCTS, require
from specialized_rules import studies
from cashbook import operate
from entry_diagnostics import retry

# Although the matching rule pre-dates the 23rd's night session, the retrospective
# comparison was examined after 21:00. Exclude that whole exchange session here.
SINCE = "2026-12-25"


def balances(a):
    closed = [t for t in a.orders if t.leg.reason != "open"]
    opened = [t for t in a.orders if t.leg.reason == "open"]
    realized = sum(t.priced.net for t in closed)
    floating = sum(t.priced.net for t in opened)
    require(len(opened) <= 1 and realized + floating == sum(a.net), "RETRY_BALANCE")
    return dict(
        closed=len(closed),
        realized=realized,
        mark=floating,
        net=realized + floating,
        breach=sum(-t.priced.net > t.cap for t in closed),
    )


def compare(series):
    normal = [v for v in series if v["day"] >= SINCE]
    second = retry(normal)
    observations = {}
    for p in PRODUCTS:
        for s in studies(p):
            pair = {}
            for case in ("base", "stress"):
                reference = operate(normal, p, s.key, case=case, weekly=True)
                alternative = operate(second, p, s.key, case=case, weekly=True)
                repeat = sum(
                    isinstance(normal[t.begin]["events"][p][s.key]["paths"]["base"], str) for t in alternative.orders
                )
                pair[case] = dict(first=balances(reference), retry=balances(alternative), repeat=repeat)
            observations[p + "/" + s.key] = pair
    return dict(since=SINCE, dates=len(normal), policies=observations)


def csv_bytes(data):
    f = StringIO()
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(
        "品种 代码 规则 计分起点 交易日 口径 原已平仓 原含浮动净额元 重试成交数 重试版已平仓 重试版已实现元 重试版浮动元 重试版净额元 差额元 重试版超限".split()
    )

    def c(v):
        return f"{v / 100:.2f}" if data["dates"] else ""

    for p in PRODUCTS:
        for rule in studies(p):
            for key, label in (("base", "基础"), ("stress", "加压")):
                record = data["policies"][p + "/" + rule.key][key]
                a, b = record["first"], record["retry"]
                writer.writerow(
                    [
                        NAMES[p],
                        p,
                        rule.title,
                        SINCE,
                        data["dates"],
                        label,
                        a["closed"],
                        c(a["net"]),
                        record["repeat"],
                        b["closed"],
                        c(b["realized"]),
                        c(b["mark"]),
                        c(b["net"]),
                        c(b["net"] - a["net"]),
                        b["breach"],
                    ]
                )
    return f.getvalue().encode("utf-8-sig")
