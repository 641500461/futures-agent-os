"""Expanding windows. Training cannot open a receipt that reaches the test year."""

from __future__ import annotations

import argparse
from fractions import Fraction
from focus_rules import DAYS, YEARS, PRODUCTS, KEYS, TIERS, HERE, require, read, publish, src
from focus_source import STAGE, ARCHIVE, spans, part, validate
from spread_account import TRAIN_CASES, Panel, selection, operate, identity


def load_until(year, staged=False):
    require(year in (*YEARS[2:], YEARS[-1] + 1), "FORECAST_YEAR")
    data = []
    for n, (a, b, end, _) in enumerate(spans()):
        if int(DAYS[a][:4]) >= year:
            break
        require(int(DAYS[end - 1][:4]) < year and end >= b, "TRAINING_OVERHANG")
        scope = STAGE if staged else ARCHIVE
        f = part(scope, n)
        if staged:
            require(read(scope / f"{n:02}.done.json")["digest"] == src.digest(f), "UNSEALED")
        content = read(f)
        validate(n, content)
        data.extend(content["series"])
    dates = tuple(r["day"] for r in data)
    require(dates == tuple(d for d in DAYS if int(d[:4]) < year), "TRAINING_SPAN")
    return data


def panel(rows, p):
    t = {k: [] for k in KEYS[p]}
    for x in rows:
        r = x["markets"][p]
        for k, v in t.items():
            v.append(None if isinstance(r, str) else r["event"] if k in r["codes"] else False)
    return Panel(tuple(x["day"] for x in rows), {k: tuple(v) for k, v in t.items()})


def rank(options):
    """A second calculation compares rational numbers without consulting later metrics."""
    ranks = []
    for (key, tier), cases in options.items():
        if cases["base"]["trades"] < 10:
            continue
        if any(
            v["ex1"] <= 0 or v["breach"] or v["over_cap"] or v["margin_call"] or v["incomplete"] for v in cases.values()
        ):
            continue
        scores = [v["ex1"] for v in cases.values()]
        risk = max([100000] + [v["dd"] for v in cases.values()])
        ranks.append((-Fraction(min(scores), risk), tier, key))
    ranks.sort()
    return [identity(key, tier) for _, tier, key in ranks]


def train(p, x, year, pace=None):
    cutoff = year - 1
    n = sum(d[:4] <= str(cutoff) for d in x.days)
    require(n > 0 and x.days[:n] == tuple(d for d in DAYS if int(d[:4]) <= cutoff), "CUTOFF")
    fields = ("trades", "ex1", "dd", "breach", "over_cap", "margin_call", "incomplete")
    rows = {}
    for key in KEYS[p]:
        for tier in TIERS:
            stats = {}
            for case in TRAIN_CASES:
                m = operate(x, case, key, tier, through=cutoff).metric
                require(m["last"] == x.days[n - 1], "FIT_END")
                stats[case] = {k: m[k] for k in fields}
            rows[key, tier] = stats
        if pace:
            pace.pace()
    chosen, score, eligible = selection(rows)
    ordered = rank(rows)
    name = identity(*chosen) if chosen else None
    require((ordered[0] if ordered else None) == name and len(ordered) == eligible, "SELECTION_MISMATCH")
    return dict(
        training_days=n,
        through=x.days[n - 1],
        picked=name,
        score=score,
        ranking=ordered,
        inputs={identity(*tag): obj for tag, obj in rows.items()},
    )


def decisions(year, check=False, staged=False):
    require(year in YEARS[2:], "PREDICTION")
    history = load_until(year, staged)
    pace = src.Pacer()
    picks = {p: train(p, panel(history, p), year, pace) for p in PRODUCTS}
    publish(HERE / "decisions" / f"{year}.json.gz", dict(year=year, products=picks), check)
    print(year, len(history), {p: x["picked"] or "cash" for p, x in picks.items()}, flush=True)


def policies(p, x, pace=None):
    out = {}
    choices = {}
    for y in YEARS[2:]:
        expected = read(HERE / "decisions" / f"{y}.json.gz")["products"][p]
        require(expected == train(p, x, y, pace), "FUTURE_AFFECTED_CHOICE")
        name = expected["picked"]
        choices[y] = None
        if name:
            k, t = name.split("-")
            choices[y] = (k, int(t))
        out[str(y)] = {k: v for k, v in expected.items() if k != "inputs"}
    return choices, out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("year", type=int, choices=YEARS[2:])
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--staged", action="store_true")
    group.add_argument("--check", action="store_true")
    args = ap.parse_args()
    decisions(args.year, args.check, args.staged)
