"""Can past rankings carry over to the next calendar year? Retrospective chronology, no independent holdout."""

from __future__ import annotations

import argparse
from fractions import Fraction
from statistics import median
from balance_rules import HERE, SPECS, DAYS, Panel, src, build, read, require, publish
from balance_labels import group as group_of, NICK, FEATURED
from protect_book import operate, summary
from protect_eval import healthy
from protect_labels import amount as money, content, CASES

PLAN = read(HERE / "calendar-plan.json")
OUTPUT = HERE / "calendar.json.gz"
SCOPE = {g: sorted(n for n, s in SPECS.items() if group_of(s) == g and s.slots == 1) for g in PLAN["groups"]}
NAMES = [n for a in SCOPE.values() for n in a]
TIMES = PLAN["costs"]
TESTS = PLAN["starts"]
require(len(NAMES) == len(set(NAMES)) == 51 and all(FEATURED[g] in ns for g, ns in SCOPE.items()), "RANKING_UNIVERSE")


def bounded(x, a, z):
    require(0 <= a < z <= len(x.days), "CUT")
    return Panel(x.days[a:z], {p: seq[a:z] for p, seq in x.signals.items()})


def compact(b):
    m = summary(b)
    require(m["net"] == sum(b.net) and all(o.leg.through <= b.days[-1] for o in b.orders), "YEAR_END")
    return dict(clean=healthy(m), **{k: m[k] for k in ("net", "dd", "trades", "fee", "slip", "breach", "cohort_over")})


def rank(records):
    """Read training data only. Use exact integer-derived fractions, including for the tie breaks."""
    eligible = {n: v for n, v in records.items() if v["trades"] > 0 and v["clean"]}
    require(eligible, "EMPTY_TRAINING_SET")
    return sorted(
        eligible, key=lambda n: (-Fraction(eligible[n]["net"], max(1, eligible[n]["dd"])), -eligible[n]["net"], n)
    )


def choose(history):
    require(set(history) == set(NAMES), "TRAINING_NAMES")
    return {g: rank({n: history[n] for n in ns}) for g, ns in SCOPE.items()}


def train(x, y):
    require(all(int(t[:4]) < y for t in x.days), "TRAIN_END")
    histories = {}
    for n in NAMES:
        b = operate(x, SPECS[n], "stress")
        histories[n] = compact(b)
    return histories, choose(histories)


def evaluate_year(future, y, rankings, pace):
    require(all(int(t[:4]) == y for t in future.days), "TEST_WINDOW")
    records = {}
    for g, ns in SCOPE.items():
        k = rankings[g][0]
        fixed = FEATURED[g]
        tested = {}
        paths = set()
        for n in ns:
            tested[n] = {}
            for c in TIMES:
                b = operate(future, SPECS[n], c)
                tested[n][c] = compact(b)
                if c == "stress":
                    paths.add(tuple(b.net))
            if pace:
                pace.pace()
        scores = [r["stress"]["net"] for r in tested.values()]
        value = tested[k]["stress"]["net"]
        records[g] = dict(
            leader=k,
            fixed=fixed,
            paths=len(paths),
            n=len(ns),
            median=median(scores),
            ahead=sum(v > value for v in scores),
            same=sum(v == value for v in scores),
            test=tested,
        )
    return records


def run(x, pace):
    folds = {}
    for y in TESTS:
        cut = next(i for i, t in enumerate(x.days) if int(t[:4]) >= y)
        end = next((i for i, t in enumerate(x.days) if int(t[:4]) > y), len(x.days))
        prefix = bounded(x, 0, cut)
        training, ranking = train(prefix, y)
        future = bounded(x, cut, end)
        groups = evaluate_year(future, y, ranking, pace)
        folds[str(y)] = dict(
            through=prefix.days[-1],
            start=future.days[0],
            end=future.days[-1],
            stop=cut,
            groups=groups,
            history=training,
            ranks=ranking,
        )
        print("Training end", prefix.days[-1], "held year", y, len(future.days), len(groups), flush=True)
    # Only after all held-year work, compare each training path to the original whole order ledger.
    for n in NAMES:
        reference = operate(x, SPECS[n], "stress")
        for q in folds.values():
            j = q["stop"]
            prior = operate(bounded(x, 0, j), SPECS[n], "stress")
            require(
                prior.net == reference.net[:j] and prior.orders == [t for t in reference.orders if t.begin < j],
                "PREFIX_CASH",
            )
            require(compact(prior) == q["history"][n] and all(t.end < j for t in prior.orders), "PREFIX_POSITIONS")
        if pace:
            pace.pace()
    return folds


def tables(folds, check):
    overview = []
    details = []
    for year, q in folds.items():
        for group, t in q["groups"].items():
            k = t["leader"]
            original = q["history"][k]
            v = t["test"][k]
            test = v["stress"]
            fixed = t["test"][t["fixed"]]["stress"]
            row = {
                "训练截止": q["through"],
                "检验年": year,
                "检验首日": q["start"],
                "检验末日": q["end"],
                "范围": NICK[group],
            }
            overview.append(
                {
                    **row,
                    "候选数": t["n"],
                    "可排序": len(q["ranks"][group]),
                    "检验期不同加压路径": t["paths"],
                    "历史首位": k,
                    "训练成交": original["trades"],
                    "训练净额元": money(original["net"]),
                    "训练回撤元": money(original["dd"]),
                    "当年笔数": test["trades"],
                    "当年加压净额元": money(test["net"]),
                    "当年加压回撤元": money(test["dd"]),
                    "未超限": int(test["clean"]),
                    "当年净额更高的规则数": t["ahead"],
                    "相同净额数": t["same"],
                    "组内当年净额中位元": money(t["median"]),
                    "预设主方案": t["fixed"],
                    "预设当年加压净额元": money(fixed["net"]),
                    "当年晚5分钟加压元": money(v["plus5_stress"]["net"]),
                    "当年晚10分钟加压元": money(v["plus10_stress"]["net"]),
                    "当年下一档加压元": money(v["combined"]["net"]),
                }
            )
            for n, outcomes in t["test"].items():
                r = q["ranks"][group]
                for cost, d in outcomes.items():
                    details.append(
                        {
                            **row,
                            "账户": n,
                            "历史名次": r.index(n) + 1 if n in r else None,
                            "情景": CASES[cost],
                            "检验成交": d["trades"],
                            "净额元": money(d["net"]),
                            "回撤元": money(d["dd"]),
                            "手续费元": money(d["fee"]),
                            "滑点元": money(d["slip"]),
                            "单笔超限": d["breach"],
                            "合计超限": d["cohort_over"],
                            "未超限": int(d["clean"]),
                        }
                    )
    require(len(overview) == 32 and len(details) == 1020, "FOLDS")
    publish(OUTPUT, folds, check)
    publish(HERE / "calendar.csv", content(overview), check)
    publish(HERE / "calendar-detail.csv", content(details), check)
    print("Frozen yearly prefixes", len(NAMES) * len(TESTS), "new-year ledgers", len(details), flush=True)


def evaluate(check=False):
    x, _ = build()
    require((DAYS[0], DAYS[-1]) == (PLAN["from"], PLAN["through"]), "RANGE")
    tables(run(x, src.Pacer()), check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
