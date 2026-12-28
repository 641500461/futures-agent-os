"""Attribution over all subsets of the five original legs, with the spending rules and seat limits held fixed."""

from __future__ import annotations

import argparse
from dataclasses import replace
from itertools import combinations

from protect_rules import HERE, PRODUCTS, NAMES, CU, read, require, publish, src
from protect_book import panel, operate, summary, identity
from protect_eval import BOTH, STARTS, RESULT
from protect_cross import SCOPE, FUNDED, ATTR, PLAN as CROSS
from protect_dependence import members, OUTPUT as MISSES, JULY, index, miss
from protect_lag import WIDTH, FULL, increments
from protect_labels import CASES, amount as money, content
from swing_book import stamp

PLAN = read(HERE / "contribution-plan.json")
OUTPUT = HERE / "contribution-results.json.gz"
FLAGS = {p: 1 << i for i, p in enumerate(PRODUCTS)}
require(
    tuple(PLAN["products"]) == PRODUCTS and tuple(PLAN["starts"]) == STARTS and tuple(PLAN["costs"]) == BOTH,
    "CONTRIBUTION_PLAN",
)


def restrict(spec, bits):
    require(0 <= bits <= FULL and tuple(row[0] for row in spec.rules) == PRODUCTS, "MARKET_BITS")
    return replace(spec, rules=tuple(row for row in spec.rules if bits & FLAGS[row[0]]))


def row(m):
    return dict(
        net=m["net"], tail=m["after_both"], drawdown=m["dd"], trades=m["trades"], worst_year=min(m["annual"].values())
    )


def paired(states, p, q):
    """Compare legs together versus apart, equally weighting each state of the other three legs."""
    require(p != q, "INTERACTION_PAIR")
    a, b = FLAGS[p], FLAGS[q]
    bases = [u for u in range(FULL + 1) if not u & (a | b)]
    require(len(bases) == 8, "INTERACTION_STATES")
    result = {}
    for k in ("net", "tail", "drawdown"):
        shifts = [states[u | a | b][k] - states[u | a][k] - states[u | b][k] + states[u][k] for u in bases]
        result[k] = dict(
            total=sum(shifts),
            positive=sum(v > 0 for v in shifts),
            negative=sum(v < 0 for v in shifts),
            low=min(shifts),
            high=max(shifts),
        )
    return result


def explain_cu(x, spec, y, c, b, removed, memo):
    """Bridge an unavailable opening price to the different experiment of removing all CU opportunities."""
    check = memo["rows"][memo["july"]]
    key = next(r[1] for r in spec.rules if r[0] == CU)
    skipped = operate(miss(x, CU, x.days.index(JULY), key), spec, c, first=y)
    sm = summary(skipped, True)
    require((sm["net"], sm["after_both"]) == (check["net"], check["tail"]) and skipped.flow["empty"] > 0, "ONE_COPPER")
    outcomes = {}
    for title, book in (("full", b), ("skip", skipped), ("absent", removed)):
        m = summary(book, True)
        positions = index(book)
        added = sorted(positions - index(b))
        lost = sorted(index(b) - positions)
        require(m["net"] - b.metric["net"] == sum(t[-1] for t in added) - sum(t[-1] for t in lost), "OPPORTUNITY_CASH")
        outcomes[title] = dict(
            **row(m),
            best_year=m["best_year"],
            best_year_profit=m["net"] - m["after_year"],
            next_three=m["after_year"] - m["after_both"],
            year2024=m["annual"]["2024"],
            cu=sum(t[-1] for t in positions if t[0] == CU),
            added=added,
            lost=lost,
        )
    return outcomes


def replay(x, spec, y, c, old, primary, parts, misses, pace):
    states = {}
    work = {}
    for bits in range(FULL + 1):
        b = operate(x, restrict(spec, bits), c, first=y)
        m = summary(b, True)
        states[bits] = row(m)
        if bits == 0:
            require(not any(states[0].values()), "CASH_ONLY")
        if bits == FULL:
            require(m == old, "FULL_RECONCILIATION")
        if bits in (FULL, FULL ^ FLAGS[CU]):
            work[bits] = b
        if pace and bits % 8 == 7:
            pace.pace()
    for p, k, tier in spec.rules:
        single = primary[p][identity(k, tier)]["metrics" if y == 2021 else "recent"][c]
        require(states[FLAGS[p]] == row(single), "SINGLE_RECONCILIATION")
        s = states[FULL ^ FLAGS[p]]
        ref = parts[p]
        require(
            (s["net"], s["tail"], s["drawdown"]) == (ref["without"], ref["without_tail"], ref["without_dd"]),
            "DROP_RECONCILIATION",
        )
        require(s["net"] + ref["net"] - ref["replacement"] == states[FULL]["net"], "CROWDED_OUT")
    copper = explain_cu(x, spec, y, c, work[FULL], work[FULL ^ FLAGS[CU]], misses) if misses else {}
    return dict(
        states=list(states.values()),
        increments=increments(states),
        pairs={p + "+" + q: paired(states, p, q) for p, q in combinations(PRODUCTS, 2)},
        copper=copper,
    )


def export(output, attrs, check):
    rows, links, cu, changed = [], [], [], []
    for y in STARTS:
        for c in BOTH:
            for n, doc in output[str(y)][c].items():
                tag = {"起点": y, "成本": CASES[c], "组合": n}
                states = doc["states"]
                orig = states[FULL]
                parts = attrs[str(y)][c]["details"][n]["parts"]
                for p in PRODUCTS:
                    drop = states[FULL ^ FLAGS[p]]
                    v = doc["increments"][p]
                    rows.append(
                        {
                            **tag,
                            "成员": NAMES[p],
                            "组合净额元": money(orig["net"]),
                            "单独净额元": money(states[FLAGS[p]]["net"]),
                            "直接入账元": money(parts[p]["net"]),
                            "移除后净额元": money(drop["net"]),
                            "移除后替代交易影响元": money(parts[p]["replacement"]),
                            "最后加入净贡献元": money(orig["net"] - drop["net"]),
                            "全部顺序平均净贡献元": money(v["net"] / WIDTH),
                            "移除后再剔除元": money(drop["tail"]),
                            "全部顺序平均剔除后贡献元": money(v["tail"] / WIDTH),
                            "全部顺序平均回撤增量元": money(v["drawdown"] / WIDTH),
                            "全部顺序平均最差年增量元": money(v["worst_year"] / WIDTH),
                            "全部顺序平均成交增量": round(v["trades"] / WIDTH, 3),
                        }
                    )
                for pair, v in doc["pairs"].items():
                    p, q = pair.split("+")
                    links.append(
                        {
                            **tag,
                            "成员一": NAMES[p],
                            "成员二": NAMES[q],
                            "背景数": 8,
                            "净额交互为正": v["net"]["positive"],
                            "净额交互为负": v["net"]["negative"],
                            "净额交互均值元": money(v["net"]["total"] / 8),
                            "最小元": money(v["net"]["low"]),
                            "最大元": money(v["net"]["high"]),
                            "剔除后交互均值元": money(v["tail"]["total"] / 8),
                            "回撤交互均值元": money(v["drawdown"]["total"] / 8),
                        }
                    )
                for title in ("full", "skip", "absent") if doc["copper"] else ():
                    s = doc["copper"][title]
                    key = {
                        **tag,
                        "沪铜处理": {"full": "全部保留", "skip": "仅漏掉2024-07-17", "absent": "全段移除"}[title],
                    }
                    cu.append(
                        {
                            **key,
                            "成交": s["trades"],
                            "组合净额元": money(s["net"]),
                            "沪铜入账元": money(s["cu"]),
                            "其他品种入账元": money(s["net"] - s["cu"]),
                            "2024年净额元": money(s["year2024"]),
                            "最佳年": s["best_year"],
                            "扣最佳年元": money(s["best_year_profit"]),
                            "扣余下三笔元": money(s["next_three"]),
                            "剔除后元": money(s["tail"]),
                            "比原组合新增成交": len(s["added"]),
                            "比原组合减少成交": len(s["lost"]),
                        }
                    )
                    for code, label in (("added", "新增"), ("lost", "失去")):
                        for p, month, entry, side, end, pnl in s[code]:
                            changed.append(
                                {
                                    **key,
                                    "变化": label,
                                    "成员": NAMES[p],
                                    "合约": month,
                                    "方向": "多" if side == 1 else "空",
                                    "开仓": stamp(entry),
                                    "平仓": stamp(end),
                                    "该笔净额元": money(pnl),
                                    "对组合净额变化元": money(pnl if code == "added" else -pnl),
                                }
                            )
    for name, data in (
        ("contributions", rows),
        ("interactions", links),
        ("cu-absence", cu),
        ("cu-reallocation", changed),
    ):
        publish(HERE / (name + ".csv"), content(data), check)
        print(name, len(data), flush=True)


def evaluate(check=False):
    x = panel()
    primary = read(RESULT)["accounts"]
    prev = read(FUNDED)
    attrs = read(ATTR)
    miss_data = read(MISSES)
    tags = ["S2-GN-HS-two", CROSS["probe"], *members(prev)]
    require(len(set(tags)) == len(tags) == 8, "FIXED_MEMBERSHIP")
    results = {}
    pace = src.Pacer()
    for y in STARTS:
        for c in BOTH:
            current = {}
            available = miss_data[str(y)][c]["members"]
            require(set(available) == set(tags[2:]), "ADMITTED_ACCOUNTS")
            for n in tags:
                current[n] = replay(
                    x,
                    SCOPE[n],
                    y,
                    c,
                    prev[str(y)][n][c],
                    primary,
                    attrs[str(y)][c]["details"][n]["parts"],
                    available.get(n),
                    pace,
                )
            results.setdefault(str(y), {})[c] = current
            print("Products", y, c, len(current) * (FULL + 1), flush=True)
    publish(OUTPUT, results, check)
    export(results, attrs, check)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    evaluate(arg.parse_args().check)
