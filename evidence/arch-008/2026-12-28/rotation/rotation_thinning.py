"""Conditional count-matched checks. No later signal can backdate an entry or change a grade."""

from __future__ import annotations

import argparse
from collections import defaultdict, Counter
import numpy as np

from rotation_rules import HERE, HOG, NAMES, TIERS, PRODUCTS, PROFILES, read, publish, require, src
from rotation_source import history
from rotation_walk import panel
from rotation_eval import RESULT
from rotation_exports import Tables, COST, amount
from spread_account import identity
from focus_placebo import replay, scalar, reference

SPEC = read(HERE / "thinning-plan.json")
PAIRS = SPEC["contrasts"]
DRAWS = SPEC["draws"]
FAMILY = SPEC["family"]
require(
    DRAWS == 4999
    and FAMILY == len(PAIRS) * 8 == 136
    and SPEC["groupings"] == ["year", "half"]
    and SPEC["first"] == [2021, 2023]
    and SPEC["costs"] == ["base", "stress"]
    and {(p, k) for p, k, s in PAIRS if s == "X"} == {(p, v[0]) for p, v in PROFILES.items()},
    "MATCH_PLAN",
)
SCHEMA = {
    "thinning": "品种 父规则 对照规则 分层 起始年 成本 父信号 对照信号 保留不动信号 可交换信号 父规则成交 对照成交 对照组成交中位 父净额元 对照净额元 对照组净额中位元 对照组净额5%元 对照组净额95%元 超出中位元 随机相等数 随机更高数 随机次数 含本次不低于观察值比例 多重对照上调比例"
}


def eligible(x, p, source, filtered):
    fixed = set()
    observed = []
    regime = source == "T0+H1"
    if regime:
        require(p == HOG and filtered == "T1", "BRANCH")
    for i, actual in enumerate(x.tables[filtered]):
        original = x.tables["T0" if regime else source][i]
        weak = x.tables["H1"][i] if regime else None
        if weak:
            require(not x.tables["H0"][i] and weak == actual, "FIXED_REVERSAL")
            original = weak
            fixed.add(i)
        if actual:
            require(actual == original, "SAME_SIGNAL_REQUIRED")
        if original:
            observed.append((i, original, bool(actual)))
    return observed, fixed


def strata(day, side, group):
    require(group in ("year", "half"), "TIME_BIN")
    return (day[:4], int(day[5:7]) > 6 if group == "half" else None, side)


def shuffle(days, entries, fixed, group, seed, draws=DRAWS):
    samples = np.zeros((len(entries), draws + 2), dtype=np.int8)
    clusters = defaultdict(list)
    flexible = 0
    for j, (i, e, keep) in enumerate(entries):
        side = e["side"]
        require(side in (-1, 1), "DIRECTION")
        samples[j, 0] = side if keep else 0
        samples[j, 1] = side
        if i in fixed:
            require(keep, "FROZEN")
            samples[j, 2:] = side
        else:
            clusters[strata(days[i], side, group)].append(j)
    g = np.random.default_rng(seed)
    for idx in clusters.values():
        labels = samples[idx, 0]
        selected = np.count_nonzero(labels)
        if 0 < selected < len(labels):
            flexible += len(labels)
        trial = g.permuted(np.broadcast_to(labels, (draws, len(idx))), axis=1)
        require(np.all(np.count_nonzero(trial, axis=1) == selected), "COUNT_MATCH")
        samples[idx, 2:] = trial.T
    return samples, flexible


def compare(x, p, source, filtered, number, results, pace):
    observations, fixed = eligible(x, p, source, filtered)
    tier = TIERS[p]
    checks = 0
    for first, block in zip(SPEC["first"], ("metrics", "recent"), strict=True):
        offset = next(i for i, d in enumerate(x.days) if int(d[:4]) >= first)
        days = x.days[offset:]
        rows = [(i - offset, e, b) for i, e, b in observations if i >= offset]
        frozen = {i - offset for i in fixed if i >= offset}
        for group in SPEC["groupings"]:
            random, active = shuffle(days, rows, frozen, group, [SPEC["seed"], number, first, int(group == "half")])
            for c in SPEC["costs"]:
                net, orders = replay(rows, random, tier, c)
                for col in (0, 1, 2, 2 + DRAWS // 2, 1 + DRAWS):
                    check = scalar(days, rows, random[:, col], tier, c)
                    require((net[col], orders[col]) == (check["net"], check["trades"]), "CASH_LEDGER")
                    checks += 1
                    if col < 2:
                        k = (filtered, source)[col]
                        if k != "T0+H1":
                            known = results[identity(k, tier)][block][c]
                            require(
                                all(
                                    check[field] == known[field]
                                    for field in ("net", "trades", "fee", "slip", "annual", "dd", "breach")
                                ),
                                "FROZEN_RESULTS",
                            )
                ref = reference(net[0], net[2:], orders[2:])
                require(ref["lower"] + ref["equal"] + ref["higher"] == DRAWS, "REFERENCE")
                yield dict(
                    p=p,
                    parent=source,
                    key=filtered,
                    group=group,
                    first=first,
                    cost=c,
                    signals=len(rows),
                    selected=sum(int(a) for i, e, a in rows),
                    frozen=len(frozen),
                    movable=active,
                    baseline=int(net[1]),
                    actual=int(net[0]),
                    count=int(orders[0]),
                    start_count=int(orders[1]),
                    ref=ref,
                    checks=checks,
                )
                pace.pace()


def emit(t, r):
    z = r["ref"]
    f = z["cash"]
    t.put(
        "thinning",
        NAMES[r["p"]],
        r["parent"],
        r["key"],
        "年份与方向" if r["group"] == "year" else "半年与方向",
        r["first"],
        COST[r["cost"]],
        r["signals"],
        r["selected"],
        r["frozen"],
        r["movable"],
        r["start_count"],
        r["count"],
        z["typical_count"],
        *[amount(v) for v in (r["baseline"], r["actual"], f["50"], f["5"], f["95"], r["actual"] - f["50"])],
        z["equal"],
        z["higher"],
        DRAWS,
        round(z["tail"], 6),
        round(min(1.0, z["tail"] * FAMILY), 6),
    )


def run(check=False):
    history_rows = history()
    inputs = {p: panel(history_rows, p) for p in PRODUCTS}
    results = read(RESULT)["products"]
    pace = src.Pacer()
    t = Tables(SCHEMA)
    records = []
    counts = Counter()
    for index, (p, source, filtered) in enumerate(PAIRS):
        for row in compare(inputs[p], p, source, filtered, index, results[p], pace):
            emit(t, row)
            records.append(row)
            counts["scalar"] += 5
            counts["random_schedules_with_costs"] += DRAWS
            counts["above_median"] += int(row["actual"] > row["ref"]["cash"]["50"])
            counts["nominal_tail"] += int(row["ref"]["tail"] <= 0.05)
            counts["adjusted_tail"] += int(row["ref"]["tail"] * FAMILY <= 0.05)
    require(len(records) == t.counts["thinning"] == FAMILY, "COMPARISONS")
    publish(HERE / "thinning.csv", t.buffers["thinning"].getvalue().encode("utf-8-sig"), check)
    publish(HERE / "thinning.json.gz", dict(summary=counts, records=records), check)
    print("thinning", len(records), dict(counts))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
