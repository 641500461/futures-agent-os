"""Additional diagnostics. Neither benchmark groups nor future results influence the five-market list."""

from __future__ import annotations

import argparse
from decimal import Decimal
from fractions import Fraction
from itertools import combinations
from statistics import median

from shortlist import (
    COMMON,
    EQUAL,
    N,
    NAMES,
    PRODUCTS,
    ROOT,
    YEARS,
    csv_bytes,
    label,
    read,
    require,
    rows,
    yuan,
)
from shortlist_history import COSTS, SCOPES, frozen, sample
from rotation_source import history
from rotation_rules import publish
from rotation_breadth import compete
from spread_account import operate
from spread_eval import validate_book

PLAN = read(ROOT / "evaluation-plan.json")
GROUPS = tuple(combinations(PRODUCTS, N))
require(len(GROUPS) == 252 and PLAN["task"] == "ARCH-008", "SECOND_PLAN")


def distribution(values, selected):
    require(len(values) == len(GROUPS) and selected in values, "MISSING_COMBINATION")
    mid = median(values)
    return {
        "入选净额元": yuan(selected),
        "同规模中位元": f"{mid / 100:.3f}",
        "高于中位": int(selected > mid),
        "更高组数": sum(v > selected for v in values),
        "相同组数": values.count(selected),
        "更低组数": sum(v < selected for v in values),
        "名次": 1 + sum(v > selected for v in values),
    }


def benchmark(panels, decision, targets):
    year = decision["year"]
    chosen = frozenset(decision["selected"])
    require(len(chosen) == N and all(d.startswith(str(year)) for d in panels[PRODUCTS[0]].days), "CURRENT_YEAR")
    for rule in COMMON:
        for case, name in COSTS.items():
            outcomes = []
            selected = None
            for group in GROUPS:
                b, _ = compete(panels, group, rule, "small", case)
                m = b.metric
                require(not m["over_cap"] and not m["incomplete"] and not m["margin_call"], "CONTROL_RISK")
                if frozenset(group) == chosen:
                    selected = m["net"]
                outcomes.append(m["net"])
            require(selected == targets[year, rule, name], "DECISION_RECONCILIATION")
            yield {
                "年份": year,
                "训练截至": decision["last"],
                "品种": label(decision["selected"]),
                "规则": rule,
                "成本": name,
                **distribution(outcomes, selected),
            }


def leaders(panels, decision):
    year = decision["year"]
    for p in PRODUCTS:
        x = panels[p]
        require(x.days[0] > decision["last"] and all(d.startswith(str(year)) for d in x.days), "EVAL_ONLY")
        active = Fraction(decision["scores"][p]) > 0
        k = decision["leaders"][p] if active else ""
        out = {
            "年份": year,
            "训练截至": decision["last"],
            "品种": NAMES[p],
            "代码": p,
            "当年入选五种": int(p in decision["selected"]),
            "上年末名次": decision["ordered"].index(p) + 1,
            "当年规则": k or "空仓",
        }
        for case, name in {**COSTS, "combined": "延后加压"}.items():
            if active:
                require(k in COMMON, "LEADER_KEY")
                b = operate(x, case, k, EQUAL)
                validate_book(b, case)
                m = b.metric
                require(not m["incomplete"] and not m["over_cap"] and not m["margin_call"], "LEADER_RISK")
            else:
                m = dict.fromkeys(("trades", "fee", "slip", "net", "dd", "breach"), 0)
            out.update(
                {
                    name + "笔数": m["trades"],
                    name + "手续费元": yuan(m["fee"]),
                    name + "滑点元": yuan(m["slip"]),
                    name + "净额元": yuan(m["net"]),
                    name + "回撤元": yuan(m["dd"]),
                    name + "超限": m["breach"],
                }
            )
        yield out


def run(check):
    decisions = [frozen(y) for y in YEARS[2:]]
    targets = {
        (int(r["阶段"]), r["规则"], r["成本"]): int(Decimal(r["净额元"]) * 100)
        for r in rows(ROOT / "annual-pools.csv")
        if r["范围"] == SCOPES[0]
    }
    require(len(targets) == 48, "COMPARISONS")
    data = history()
    controls = []
    results = []
    for d in decisions:
        y = d["year"]
        x = sample([r for r in data if r["day"].startswith(str(y))], (y,))
        results.extend(leaders(x, d))
        controls.extend(benchmark(x, d, targets))
        print(y, "matched 252 groups for each rule and both costs", flush=True)
    publish(ROOT / "annual-benchmark.csv", csv_bytes(controls), check)
    publish(ROOT / "annual-leaders.csv", csv_bytes(results), check)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
