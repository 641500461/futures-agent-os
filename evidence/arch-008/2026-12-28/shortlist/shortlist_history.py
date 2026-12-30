"""Use only closed partitions for each annual ranking. Evaluate the chosen markets separately."""

from __future__ import annotations

import argparse
from decimal import Decimal
from fractions import Fraction
from statistics import median

from shortlist import (
    ARCHIVE,
    BOTH,
    COMMON,
    DAYS,
    EQUAL,
    FAMILIES,
    N,
    NAMES,
    PRODUCTS,
    ROOT,
    SCENARIOS,
    YEARS,
    archived,
    csv_bytes,
    grid_from,
    label,
    rank,
    read,
    require,
    rows,
    yuan,
)
from rotation_source import history
from rotation_walk import panel
from rotation_rules import PRIMARY, publish
from rotation_breadth import compete
from spread_account import operate
from spread_eval import validate_book

MATCH = ("annual", "counts", "net", "dd", "breach", "ex3", "fee", "slip", "trades", "gross", "margin_call", "over_cap")
ORDERS = ROOT / "decisions"
SCOPES = ("上年末选五", "其余五种", "原三种", "十种")
COSTS = {"base": "基础", "stress": "加压"}


def sample(data, years):
    dates = tuple(d for d in DAYS if int(d[:4]) in years)
    require(len(years) > 0 and tuple(r["day"] for r in data) == dates, "OBSERVED_DATES")
    return {p: panel(data, p) for p in PRODUCTS}


def calculate(panels, cases=SCENARIOS, check=None):
    def evaluate(p, k, case):
        b = operate(panels[p], case, k, EQUAL)
        validate_book(b, case)
        require(not b.incomplete, "PATH_INCOMPLETE")
        m = b.metric
        if check is not None:
            require(all(m[a] == check[p][k][case][a] for a in MATCH), "ORIGINAL_REPLAY")
        return m

    return {p: {k: {case: evaluate(p, k, case) for case in cases} for k in COMMON} for p in PRODUCTS}


def train(year):
    require(year in YEARS[2:], "EVAL_YEAR")
    data = history(year)
    years = tuple(y for y in YEARS if y < year)
    grid = calculate(sample(data, years), ("base", "stress", "combined"))
    r = rank(grid, years)
    return dict(
        year=year,
        last=data[-1]["day"],
        sessions=len(data),
        selected=list(r.take),
        scores={p: str(r.scores[p]) for p in r.order},
        leaders={p: r.strongest(p) for p in r.order},
        ordered=list(r.order),
    )


def frozen(year):
    decision = read(ORDERS / f"{year}.json")
    end = tuple(d for d in DAYS if int(d[:4]) < year)
    scores = {p: Fraction(v) for p, v in decision["scores"].items()}
    order = sorted(scores, key=lambda p: (-scores[p], p))
    require(
        year in YEARS[2:]
        and decision["year"] == year
        and (decision["last"], decision["sessions"]) == (end[-1], len(end))
        and set(order) == set(PRODUCTS)
        and decision["ordered"] == order
        and decision["selected"] == order[:N],
        "PRIOR_PARTITIONS",
    )
    return decision


def sensitivity(grid, data):
    variants = {}
    for year in YEARS:
        years = tuple(y for y in YEARS if y != year)
        kept = [r for r in data if int(r["day"][:4]) in years]
        variants[f"去掉{year}"] = rank(calculate(sample(kept, years), ("base", "stress", "combined")), years)
    for name, exclude in zip(("去突破组", "去趋势与切换组", "去周频组"), FAMILIES, strict=True):
        variants[name] = rank(grid, omit=exclude)
    variants["六条规则等权"] = rank(grid, equal=True)
    for name, mode in (
        ("忽略样本权重", "unweighted"),
        ("仅基础成本", "base"),
        ("仅满样本", "complete"),
        ("要求零实亏超限", "no_overrun"),
    ):
        variants[name] = rank(grid, mode=mode)
    return variants


def masks(markets):
    require(set(markets) <= set(PRODUCTS) and len(set(markets)) == len(markets) > 0, "MARKET_MASK")
    return sum(1 << PRODUCTS.index(p) for p in markets)


def read_subsets():
    result = {}
    for row in rows(ARCHIVE / "subsets.csv"):
        key = (row["规则"], row["成本"], int(row["编号"]))
        require(key not in result and int(row["品种数"]) == key[2].bit_count(), "SUBSET_KEY")
        result[key] = row
    require(len(result) == len(COMMON) * len(BOTH) * (2 ** len(PRODUCTS) - 1), "SUBSET_COUNT")
    return result


def pools(x, groups, *, year=None):
    reference = read_subsets() if year is None else None
    for rule in COMMON:
        for case, title in COSTS.items():
            for scope, markets in groups.items():
                book, info = compete(x, markets, rule, "small", case)
                m = book.metric
                require(not m["incomplete"] and not m["over_cap"] and not m["margin_call"], "SHARED_RISK")
                out = {
                    "阶段": year or "全期回看",
                    "范围": scope,
                    "规则": rule,
                    "成本": title,
                    "品种": label(markets),
                    "成交": m["trades"],
                    "毛额元": yuan(m["gross"]),
                    "手续费元": yuan(m["fee"]),
                    "滑点元": yuan(m["slip"]),
                    "净额元": yuan(m["net"]),
                    "日末回撤元": yuan(m["dd"]),
                    "实亏超限": m["breach"],
                    "成交品种数": len(info["executed"]),
                }
                if reference is not None:
                    src = reference[rule, title, masks(markets)]
                    require(
                        all(str(out[k]) == src[k] for k in ("成交", "手续费元", "滑点元", "净额元", "日末回撤元"))
                        and m["breach"] == int(src["亏损超限"]),
                        "ARCHIVED_SUBSET",
                    )
                    amounts = [
                        Decimal(v["净额元"])
                        for (k, c, j), v in reference.items()
                        if k == rule and c == title and j.bit_count() == N
                    ]
                    require(len(amounts) == 252, "FIVE_COMBINATIONS")
                    out["全部252种五品种组合中位元"] = f"{median(amounts):.2f}"
                    out["入选五种净额名次"] = (
                        1 + sum(a > Decimal(out["净额元"]) for a in amounts) if len(markets) == N else ""
                    )
                    out.update({f"{y}年元": yuan(m["annual"][str(y)]) for y in YEARS})
                    require(all(out[f"{y}年元"] == src[f"{y}年元"] for y in YEARS), "SUBSET_YEARS")
                else:
                    require(m["first"].startswith(str(year)) and m["last"].startswith(str(year)), "EVAL_SLICES")
                yield out


def rolling(data, decisions):
    for year, d in decisions.items():
        chosen = tuple(d["selected"])
        rest = tuple(p for p in PRODUCTS if p not in chosen)
        x = sample([v for v in data if int(v["day"][:4]) == year], (year,))
        require(d["last"] < x[PRODUCTS[0]].days[0], "NO_OVERLAP")
        groups = dict(zip(SCOPES, (chosen, rest, tuple(PRIMARY), PRODUCTS), strict=True))
        yield from pools(x, groups, year=year)


def report(check):
    decisions = {y: frozen(y) for y in YEARS[2:]}
    data = history()
    x = sample(data, YEARS)
    original = grid_from(archived())
    grid = calculate(x, check=original)
    r = rank(grid)
    require(r == rank(original), "ARCHIVED_RANK")
    variants = sensitivity(grid, data)
    groups = {"入选五种": r.take, "原三种": tuple(PRIMARY), "十种": PRODUCTS}
    publish(ROOT / "fixed-pools.csv", csv_bytes(pools(x, groups)), check)
    publish(ROOT / "annual-pools.csv", csv_bytes(rolling(data, decisions)), check)
    change = []
    for tag, v in {"原筛选": r, **variants}.items():
        positive = [p for p in v.take if v.scores[p] > 0]
        change.append(
            {
                "对照": tag,
                "按名次前五": label(v.take),
                "前五正分品种数": len(positive),
                "第五与第六同分": int(v.scores[v.order[N - 1]] == v.scores[v.order[N]]),
                **{NAMES[p] + "名次": v.order.index(p) + 1 for p in PRODUCTS},
                **{NAMES[p] + "得分": f"{float(v.scores[p]):.4f}" for p in PRODUCTS},
            }
        )
    publish(ROOT / "sensitivity.csv", csv_bytes(change), check)
    print("Reconciled 240 accounts, 36 fixed pools, 192 annual pools.", label(r.take))
    for key, v in variants.items():
        print(key, label(v.take), sum(v.scores[p] > 0 for p in v.take))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--train", action="store_true", help="Create four past-only decisions, no evaluation.")
    opt = ap.parse_args()
    if opt.train:
        for y in YEARS[2:]:
            d = train(y)
            publish(ORDERS / f"{y}.json", d, opt.check)
            print(y, d["last"], label(d["selected"]), flush=True)
    else:
        report(opt.check)
