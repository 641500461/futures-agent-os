"""Fit and save each annual choice before inspecting outcome reports. No online update on the scoring year."""

from __future__ import annotations
import argparse
from functools import lru_cache
import numpy as np
from session_source import STUDY, PRODUCTS, SIGNS, prior, require, publish, read
from session_paths import outcome
from session_ledger import RIDGE, arm, yearly_choice, tape
from session_collect import data_file, DEST, binding, intervals, FEATURES, TRAILING

DIM = len(FEATURES) + len(TRAILING)


def target(record, flat):
    # A counterfactual unit is a training example only. Simulated account results come from separate books.
    leg = outcome(record, 4 * int(flat))
    if isinstance(leg, str):
        require(leg in ("band", "empty"), "MISSING_LABEL")
        return 0.0
    _, _, _, _, _, _, _, marks, (op, cl, _, _, a, b) = leg
    return min(3.0, max(-2.0, (sum(marks) - op - cl - a - b) / record[0]))


def trained(rows, year, key, side):
    features = []
    labels = []
    years = set()
    for d, _, _, slots in rows:
        require(int(d[:4]) < year, "FUTURE_TRAINING")
        trigger = slots[key.slot]
        if not trigger:
            continue
        record = arm(trigger, side)
        if record[0] > prior.limit(prior.START) or record[1] > prior.START:
            continue
        features.append(trigger[1])
        labels.append(target(record, key.flat))
        years.add(d[:4])
    count = len(features)
    model = dict(n=count, years=sorted(years), active=count >= 120 and len(years) >= 2)
    if not model["active"]:
        return model
    x = np.asarray(features, dtype=np.float64)
    y = np.asarray(labels, dtype=np.float64)
    require(x.shape == (count, DIM) and np.isfinite(x).all() and np.isfinite(y).all(), "FIT_ARRAYS")
    center = x.mean(axis=0)
    spread = x.std(axis=0)
    spread[spread < 1e-10] = 1
    a = np.clip((x - center) / spread, -4, 4)
    z = a - a.mean(axis=0)
    coef = np.linalg.solve(z.T @ z + np.eye(DIM) * (0.25 * count), z.T @ (y - y.mean()))
    intercept = float(y.mean() - a.mean(axis=0) @ coef)

    def numbers(values):
        return [round(float(x), 12) for x in values]

    model.update(center=numbers(center), spread=numbers(spread), coef=numbers(coef), intercept=round(intercept, 12))
    return model


def fit(p, rows, year):
    needed = [d for d in prior.dates()[1][p] if d[:4] < str(year)]
    require([r[0] for r in rows] == needed and year in range(2023, 2027), "FULL_TRAINING_YEARS")
    models = {key.tag: [trained(rows, year, key, side) for side in SIGNS] for key in RIDGE}
    return dict(
        first=needed[0],
        through=needed[-1],
        observations=len(needed),
        year=year,
        choice=yearly_choice(p, rows, year),
        models=models,
    )


def predict(model, features):
    require(model["active"] and len(features) == DIM, "INACTIVE_MODEL")
    return round(
        model["intercept"]
        + sum(
            w * max(-4, min(4, (x - c) / b))
            for w, x, c, b in zip(model["coef"], features, model["center"], model["spread"], strict=True)
        ),
        10,
    )


def decide(models, features):
    if not all(m["active"] for m in models):
        return 0, None
    up, down = [predict(m, features) for m in models]
    signal = int(up > max(down, 0.05)) - int(down > max(up, 0.05))
    return signal, [up, down]


def forecasts(rows, key, plan):
    sign = {}
    estimates = {}
    for d, _, _, slots in rows:
        info = plan[d[:4]]
        require(info["year"] == int(d[:4]) and info["through"][:4] < d[:4], "MODEL_WINDOW")
        if slot := slots[key.slot]:
            sign[d], estimates[d] = decide(info["models"][key.tag], slot[1])
    return sign, estimates


@lru_cache(maxsize=4)
def decisions(year):
    return read(STUDY / "choices" / f"{year}.json")["decisions"]


def locked(p):
    return {str(year): decisions(year)[p] for year in range(2023, 2027)}


def subset(year):
    require(binding() == read(DEST / "sources.json"), "INPUT_DRIFT")
    out = {p: [] for p in PRODUCTS}
    for n, (a, b, _, _) in enumerate(intervals()):
        if prior.dates()[0][a][:4] >= str(year):
            break
        meta = read(DEST / f"{n:02}.done.json")
        require(meta["index"] == n and meta["last"][:4] < str(year), "DIRECTORY_CLOCK")
        data = read(data_file(n))
        require(data["coverage"] == meta["stats"], "BAD_RECEIPT")
        for p in PRODUCTS:
            out[p].extend(data["series"][p])
    return out


def freeze(year, check):
    history = {} if check else subset(year)
    result = {}
    for p in PRODUCTS:
        past = [r for r in tape(p) if r[0][:4] < str(year)] if check else history[p]
        result[p] = fit(p, past, year)
    publish(STUDY / "choices" / f"{year}.json", dict(columns=FEATURES + TRAILING, decisions=result), check)
    print("frozen", year, result[PRODUCTS[0]]["through"], "markets", len(result), "fits", len(RIDGE) * 2 * len(result))


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("year", type=int, choices=range(2023, 2027))
    a.add_argument("--check", action="store_true")
    opt = a.parse_args()
    freeze(opt.year, opt.check)
