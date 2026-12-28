"""Check distinct trades and remaining cost room. A fixed-fill subtraction, never a revised order path."""

from __future__ import annotations

import argparse
from decimal import Decimal
from itertools import combinations

from shortlist import ARCHIVE, ROOT, YEARS, csv_bytes, require, rows
from rotation_rules import PP, publish

TAGS = ("B2-1500", "B2-5000", "P5-1500")
FIELDS = ("合约", "方向", "进场时间", "出场时间")


def retained(trades):
    years = {str(y): sum(v for d, v in trades if d == str(y)) for y in YEARS}
    best = min(years, key=lambda y: (-years[y], y))
    require(years[best] > 0 and sum(years.values()) == sum(v for y, v in trades), "TOP_YEAR")
    years_left = [v for d, v in trades if d != best]
    profits = sorted((v for v in years_left if v > 0), reverse=True)[:3]
    return best, len(years_left) - len(profits), sum(years_left) - sum(profits)


def run(check):
    eligible = next(s for s in rows(ROOT / "focus-summary.csv") if s["代码"] == PP)
    require(tuple(eligible["双重剔除后两档为正的账户"].split("、")) == TAGS, "SURVIVORS")
    records = [v for v in rows(ARCHIVE / "trades.csv") if v["代码"] == PP and v["账户"] in TAGS]
    lookup = {
        (v["成本"], v["账户"]): v for v in rows(ROOT / "focus-costs.csv") if v["代码"] == PP and v["来源"] == "本轮规则"
    }
    overlaps = []
    stress = []
    for cost in ("基础", "加压"):
        groups = {}
        for tag in TAGS:
            prior = lookup[cost, tag]
            raw = [r for r in records if (r["成本"], r["账户"]) == (cost, tag)]
            g = {tuple(v[k] for k in FIELDS): Decimal(v["净额元"]) for v in raw}
            require(len(g) == len(raw) == int(prior["笔数"]) and sum(g.values()) == Decimal(prior["净额元"]), "LEDGER")
            groups[tag] = g
            if cost == "加压":
                trades = [(r["入场交易日"][:4], Decimal(r["净额元"])) for r in raw]
                require(all(Decimal(r["滑点元"]) == 20 and Decimal(r["手续费元"]) == 4 for r in raw), "FIXED_COST")
                best, count, remaining = retained(trades)
                require(
                    remaining == Decimal(prior["先去年再去三笔元"]) and best == prior["最好盈利年"], "MANUAL_REMOVAL"
                )
                y, n, after = retained([(d, v - 10) for d, v in trades])
                stress.append(
                    {
                        "账户": tag,
                        "原加压笔数": len(raw),
                        "原加压最好年": best,
                        "原剔除后笔数": count,
                        "原剔除后元": f"{remaining:.2f}",
                        "原剩余每笔元": f"{remaining / count:.2f}",
                        "固定成交再扣每笔元": 10,
                        "再扣后全期元": f"{sum(g.values()) - len(raw) * 10:.2f}",
                        "再扣后最好年": y,
                        "再扣后剔除余笔数": n,
                        "再扣且剔除后元": f"{after:.2f}",
                    }
                )
        for first, second in combinations(TAGS, 2):
            a, b = groups[first], groups[second]
            same = a.keys() & b.keys()
            require(all(a[k] == b[k] for k in same), "SHARED_TRADES")
            diff = sorted(b.keys() - a.keys())
            overlaps.append(
                {
                    "成本": cost,
                    "甲": first,
                    "乙": second,
                    "甲笔数": len(a),
                    "乙笔数": len(b),
                    "完全相同笔数": len(same),
                    "仅甲净额元": f"{sum(a[k] for k in sorted(a.keys() - b.keys())):.2f}",
                    "仅乙净额元": f"{sum(b[k] for k in diff):.2f}",
                    "乙仅多一笔时的合约方向进出时间": " ".join(diff[0]) if len(diff) == 1 else "",
                }
            )
    publish(ROOT / "pp-overlap.csv", csv_bytes(overlaps), check)
    publish(ROOT / "pp-cost-room.csv", csv_bytes(stress), check)
    print("Matched", len(records), "original PP trades including both scenarios")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
