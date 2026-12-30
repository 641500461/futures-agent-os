"""Freeze four annual decisions without opening the evaluation-year partitions."""

from __future__ import annotations
import argparse
from fractions import Fraction
from statistics import median

from rotation_rules import HERE, YEARS, DAYS, PRODUCTS, COMMON, RULES, TIERS, EQUAL, fixed, read, publish, require, src
from rotation_source import history, unpack
from spread_account import Panel, TRAIN_CASES, operate, identity, selection
from spread_eval import validate_book

MODES = ("walk", "peers")
SAVED = HERE / "decisions"
FIELDS = ("trades", "ex1", "dd", "breach", "over_cap", "margin_call", "incomplete")


def panel(rows, p):
    out = {key: [] for key in RULES[p]}
    for r in rows:
        menu = unpack(p, r["markets"][p])
        for key, f in out.items():
            f.append(None if menu is None else menu.get(key, False))
    return Panel(tuple(r["day"] for r in rows), {k: tuple(v) for k, v in out.items()})


def score(observations):
    require(set(observations) == set(TRAIN_CASES), "FIT_SCENARIOS")
    if observations["base"]["trades"] < 10:
        return None
    if any(v[k] for v in observations.values() for k in ("breach", "over_cap", "margin_call", "incomplete")):
        return None
    a = min(v["ex1"] for v in observations.values())
    if a <= 0:
        return None
    return Fraction(a, max(100000, max(v["dd"] for v in observations.values())))


def transfer(p, independent):
    """The held-out market may not supply training history, budget or P&L to this rank."""
    require(set(independent) == set(PRODUCTS) - {p}, "HOLDOUT")
    ranking = []
    inputs = {}
    for key in COMMON:
        matches = [score(values[identity(key, EQUAL)]) for values in independent.values()]
        count = sum(x is not None for x in matches)
        ratio = median(x or Fraction(0) for x in matches)
        inputs[key] = dict(count=count, median=round(float(ratio), 8))
        if count >= 5:
            ranking.append((-count, -ratio, key))
    ranking.sort()
    return dict(pick=identity(ranking[0][-1], EQUAL) if ranking else None, inputs=inputs, rank=[a[-1] for a in ranking])


def local(p, inputs):
    candidates = {(k, TIERS[p]): inputs[identity(k, TIERS[p])] for k in RULES[p]}
    winner, value, eligible = selection(candidates)
    rank = sorted((-s, b, k) for (k, b), data in candidates.items() if (s := score(data)) is not None)
    names = [identity(k, b) for _, b, k in rank]
    label = identity(*winner) if winner else None
    require((names[0] if names else None) == label and len(names) == eligible, "CHOICE")
    return dict(pick=label, rank=names, score=value)


def train(x, p, year):
    require(x.days == tuple(d for d in DAYS if int(d[:4]) < year) and x.days[-1].startswith(str(year - 1)), "CUTOFF")
    table = {}
    for k, t in fixed(p):
        metrics = {}
        for case in TRAIN_CASES:
            book = operate(x, case, k, t)
            validate_book(book, case)
            require(book.metric["last"] == x.days[-1] and not book.incomplete, "TRAINING_BOOK")
            metrics[case] = {field: book.metric[field] for field in FIELDS}
        table[identity(k, t)] = metrics
    return table


def decide_year(year, rows):
    require(year in YEARS[2:], "YEAR")
    pace = src.Pacer()
    tables = {}
    for p in PRODUCTS:
        tables[p] = train(panel(rows, p), p, year)
        pace.pace()
    choices = {}
    for p in PRODUCTS:
        own = local(p, tables[p])
        other = transfer(p, {q: x for q, x in tables.items() if p != q})
        choices[p] = dict(walk=own, peers=other)
    return dict(year=year, training_sessions=len(rows), through=rows[-1]["day"], choices=choices, inputs=tables)


def run(year, check=False, staged=False):
    data = history(year, staged=staged)
    output = decide_year(year, data)
    publish(SAVED / f"{year}.json.gz", output, check)
    print(
        year,
        "last training session",
        output["through"],
        *(sum(bool(q[m]["pick"]) for q in output["choices"].values()) for m in MODES),
        "active",
        flush=True,
    )


def plan(p, mode):
    require(mode in MODES, "METHOD")
    out = {}
    for year in YEARS[2:]:
        row = read(SAVED / f"{year}.json.gz")
        require(row["year"] == year and int(row["through"][:4]) == year - 1, "PREVIOUS")
        profile = row["choices"][p][mode]["pick"]
        if not profile:
            out[year] = None
        else:
            k, t = profile.split("-")
            require(
                k in (COMMON if mode == "peers" else RULES[p]) and int(t) == (EQUAL if mode == "peers" else TIERS[p]),
                "LEGAL_PICK",
            )
            out[year] = (k, int(t))
    return out


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("year", type=int, choices=YEARS[2:])
    cli.add_argument("--staged", action="store_true")
    cli.add_argument("--check", action="store_true")
    arg = cli.parse_args()
    run(arg.year, arg.check, arg.staged)
