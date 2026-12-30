"""Allocate net and drawdown changes across all enablement orders, without changing trade priority."""

from __future__ import annotations

import argparse
from dataclasses import replace
from math import factorial
from itertools import combinations
from balance_rules import STARTS, HERE, SPECS, NAMES, read, publish, require, src, build
from balance_eval import CASH
from protect_labels import content, CASES, amount as money
from protect_book import operate, summary
from protect_eval import healthy

PLAN = read(HERE / "mechanisms.json")
CASES_USED = PLAN["members"]["scenarios"]
BOOKS = PLAN["books"]
OUTPUT = HERE / "members.json.gz"


def subsets(names):
    for i in range(len(names) + 1):
        yield from combinations(names, i)


def enabled(x, spec, y, c):
    markets = tuple(p for p, k, t in spec.rules)
    curves = {}
    for keys in subsets(markets):
        rules = tuple(r for r in spec.rules if r[0] in keys)
        if not keys:
            curves[keys] = dict(net=0, dd=0, trades=0, clean=True)
            continue
        b = operate(x, replace(spec, rules=rules), c, first=y)
        m = summary(b, True)
        curves[keys] = {k: m[k] for k in ("net", "dd", "trades")}
        curves[keys]["clean"] = healthy(m)
    return markets, curves


def attribute(markets, curves):
    """Each predecessor set occurs k! (n-k-1)! times. Use integer numerators, with n! the common denominator."""
    require(len(markets) == len(set(markets)) and set(curves) == set(subsets(markets)), "COMPLETE_SUBSETS")
    k = len(markets)
    count = factorial(k)
    result = {}
    for p in markets:
        others = tuple(q for q in markets if q != p)
        rows = []
        for base in subsets(others):
            pair = tuple(q for q in markets if q == p or q in base)
            a = curves[base]
            b = curves[pair]
            w = factorial(len(base)) * factorial(k - len(base) - 1)
            rows.append(
                dict(before=list(base), weight=w, original=a, end=b, net=b["net"] - a["net"], dd=b["dd"] - a["dd"])
            )
        require(sum(t["weight"] for t in rows) == count, "PERMUTATIONS")
        data = {}
        for field in ("net", "dd"):
            data[field] = dict(
                total=sum(t["weight"] * t[field] for t in rows),
                up=sum(t["weight"] for t in rows if t[field] > 0),
                down=sum(t["weight"] for t in rows if t[field] < 0),
                low=min(t[field] for t in rows),
                high=max(t[field] for t in rows),
                first=rows[0][field],
                last=rows[-1][field],
            )
        result[p] = dict(**data, changes=rows, count=count)
    for field in ("net", "dd"):
        require(sum(v[field]["total"] for v in result.values()) == count * curves[markets][field], "ACCOUNT_EFFICIENCY")
    return result


def tables(out, check):
    totals = []
    details = []
    for y, tests in out.items():
        for c, records in tests.items():
            for n, items in records.items():
                for p, t in items.items():
                    label = {"起点": y, "成本及时间": CASES[c], "账户": n, "品种": NAMES[p]}
                    v, d, w = t["net"], t["dd"], t["count"]
                    totals.append(
                        {
                            **label,
                            "加入次序数": w,
                            "单独净额元": money(v["first"]),
                            "最后加入净变化元": money(v["last"]),
                            "次序平均净贡献元": money(v["total"] / w),
                            "增加净额次数": v["up"],
                            "降低净额次数": v["down"],
                            "最小净贡献元": money(v["low"]),
                            "最大净贡献元": money(v["high"]),
                            "单独回撤元": money(d["first"]),
                            "最后加入回撤变化元": money(d["last"]),
                            "次序平均回撤变化元": money(d["total"] / w),
                            "降低回撤次数": d["down"],
                            "增加回撤次数": d["up"],
                            "最小回撤变化元": money(d["low"]),
                            "最大回撤变化元": money(d["high"]),
                        }
                    )
                    for z in t["changes"]:
                        a, b = z["original"], z["end"]
                        details.append(
                            {
                                **label,
                                "已加入品种": "、".join(NAMES[q] for q in z["before"]) or "空",
                                "对应次序数": z["weight"],
                                "加入前成交": a["trades"],
                                "加入后成交": b["trades"],
                                "加入前净额元": money(a["net"]),
                                "加入后净额元": money(b["net"]),
                                "增益元": money(z["net"]),
                                "加入前回撤元": money(a["dd"]),
                                "加入后回撤元": money(b["dd"]),
                                "回撤变化元": money(z["dd"]),
                                "加入前未超限": int(a["clean"]),
                                "加入后未超限": int(b["clean"]),
                            }
                        )
    publish(OUTPUT, out, check)
    publish(HERE / "members.csv", content(totals), check)
    publish(HERE / "members-detail.csv", content(details), check)
    print("Membership contributions", len(totals), "matched subsets", len(details), flush=True)


def evaluate(check=False):
    x, _ = build()
    cash = read(CASH)
    pace = src.Pacer()
    out = {}
    for y in STARTS:
        period = out[str(y)] = {}
        for case in CASES_USED:
            results = period[case] = {}
            for n in BOOKS:
                markets, curves = enabled(x, SPECS[n], y, case)
                t = cash[str(y)]["scores"][n][case]
                require(all(t[k] == curves[markets][k] for k in ("net", "dd", "trades")), "FULL_SET")
                results[n] = attribute(markets, curves)
                pace.pace()
            print("Attribution", y, case, flush=True)
    tables(out, check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
