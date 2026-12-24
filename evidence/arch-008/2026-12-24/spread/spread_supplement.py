"""Small derived tables for the earlier risk question and the post-selection comparisons."""

from __future__ import annotations

import csv
from spread_source import HERE, PRODUCTS, TIERS, read, require
from spread_medium import IDEAS, TITLES, CHECKS


def older():
    with (HERE / "medium-tiers.csv").open(encoding="utf-8-sig") as f:
        counts = list(csv.DictReader(f))
    require(len(counts) == 132, "TIER_COMPARISON")
    summary = {}
    for r in counts:
        key = r["代码"] + "|" + r["初始保护"]
        values = summary.setdefault(key, [])
        require(int(r["预算元"]) == TIERS[len(values)], "TIERS")
        values.append(
            {
                k: int(r[k])
                for k in (
                    "候选",
                    "持仓冲突",
                    "风险预算拦截",
                    "价带拦截",
                    "成交",
                    "实亏超限",
                    "基础加压均正",
                    "比千元提高",
                    "比千元降低",
                    "两情景去三大盈利均正",
                    "经济通过",
                    "1200校正通过",
                )
            }
        )
    review = read(HERE / "medium-accounts.json.gz")["accounts"]
    picked = []
    for name, r in review.items():
        if r["gate"]["economic"]:
            p, idea, stop, tier = name.split("/")
            require(p in PRODUCTS and idea in IDEAS and len(r["bounds"]) == 3, "MEDIUM_SURVIVOR")
            base, shock = (r["metrics"][k] for k in CHECKS)
            picked.append(
                dict(
                    product=p,
                    idea=TITLES[idea],
                    tier=int(tier),
                    stop=stop,
                    trades=base["trades"],
                    net=base["net"],
                    shock=shock["net"],
                    drop=shock["ex3"],
                    dd=base["dd"],
                    low=min(t["low"] for t in r["bounds"]),
                    wide=min(t["corrected"] for t in r["bounds"]),
                )
            )
    return dict(summary=summary, selected=picked)


def hog():
    control = read(HERE / "control-audit.json")
    signs = control["orientation"]

    def take(m):
        return {
            k: m[k]
            for k in ("signals", "trades", "net", "dd", "ex3", "winrate", "breach", "factor", "gross", "fee", "slip")
        }

    stats = {}
    for cost in CHECKS:
        for year in ("2021", "2023"):
            entries = control["scenarios"][year]
            paths = [take(entries[k][cost]) for k in ("P2", "ratio", "price")]
            if year == "2023":
                paths.extend(take(signs["scenarios"][cost][k]) for k in ("short", "long"))
            stats[year + "|" + cost] = paths
    return dict(rows=stats, n=signs["draws"], above={k: v["above"] for k, v in signs["scenarios"].items()})
