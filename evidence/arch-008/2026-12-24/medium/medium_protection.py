"""Post-study check of the same-entry reversal observation. No path can change its initial budget."""

from __future__ import annotations
import argparse
from medium_source import PRODUCTS, NAMES, STOPS, limit, require
from medium_data import load
from medium_eval import results, Result
from medium_contrasts import frozen_entry, clean_number, save
from medium_labels import point, cny, TYPES

MATRIX = (
    "品种 分组 初始保护 笔次 两边都亏 正向较好 净额相同 反向较好 正向均值元 反向均值元 加压正向均值元 加压反向均值元"
)
DETAIL = "编号 合约 方向 入场K线 持仓上限 单笔预算元 小时风险元 日线风险元 两套均可用 小时正向元 小时反向元 日线正向元 日线反向元 小时正向加压元 小时反向加压元 日线正向加压元 日线反向加压元"
LABELS = ("日波幅也可用", "日波幅未获准", "全部")


def compare_stops(entry, t):
    cash = t["before"]
    (risk, margin), (other, reserve) = entry.checks
    require(risk == t["risk"] <= t["cap"] == limit(cash) and margin <= cash, "BASE_CAP")
    eligible = other <= t["cap"] and reserve <= cash
    out = dict(eligible=eligible)
    for stop in STOPS:
        key = stop[0] + t["path"][1:]
        test = frozen_entry(t["p"], entry, stop, t["side"], t["fast"])
        require(isinstance(test, dict) and Result(*entry.paths[key]).start_minute == t["entry"], "NOT_PAIRED")
        out[stop] = test
    require(t["net"] == out["hour"]["voted"], "HOUR")
    return out


def aggregate(group, stop):
    legs = [v[stop] for v in group]
    n = len(group)
    return [
        n,
        sum(max(r["voted"], r["opposite"]) < 0 for r in legs),
        sum(r["voted"] > r["opposite"] for r in legs),
        sum(r["voted"] == r["opposite"] for r in legs),
        sum(r["voted"] < r["opposite"] for r in legs),
        *[clean_number(sum(r[k] for r in legs), n) for k in ("voted", "opposite", "net_stress", "rev_stress")],
    ]


def isolation(check=False):
    books = results()["primary"]
    data = load()
    detail = []
    series = []
    for key, b in sorted(books.items()):
        if b["product"] == "all" or b["stop"] != "hour":
            continue
        for t in b["orders"]:
            entry = data.rows[t["begin"]][t["p"]]
            v = compare_stops(entry, t)
            h, w = v["hour"], v["wide"]
            series.append((t["p"], v))
            detail.append(
                [
                    key,
                    t["contract"],
                    "多" if t["side"] == 1 else "空",
                    point(t["entry"]),
                    8 if t["fast"] else 32,
                    cny(t["cap"]),
                    cny(h["risk"]),
                    cny(w["risk"]),
                    int(v["eligible"]),
                    *[
                        cny(r[k])
                        for terms in (("voted", "opposite"), ("net_stress", "rev_stress"))
                        for r in (h, w)
                        for k in terms
                    ],
                ]
            )
    table = []
    for p in (*PRODUCTS, None):
        group = [v for symbol, v in series if not p or symbol == p]
        for label, f in zip(LABELS, (True, False, None), strict=True):
            rows = [v for v in group if f is None or v["eligible"] == f]
            for stop in ("hour", "wide"):
                table.append([NAMES.get(p, "全部单品种"), label, TYPES[stop], *aggregate(rows, stop)])
    save("protection", MATRIX, table, check)
    save("protection-entries", DETAIL, detail, check)
    print("same-opening comparisons", len(detail), len(table))


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    isolation(arg.parse_args().check)
