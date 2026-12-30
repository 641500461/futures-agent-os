"""Exploratory chronological ranking. Training examples are fully closed before each evaluated year."""

from __future__ import annotations
from types import SimpleNamespace
import argparse
import math
import numpy as np
from market_scope import PRODUCTS, HERE, prior, require, read, publish
from cashbook import TRACK, operate, price, path_key
from specialized_rules import studies
from specialized_eval import archive_series
from subbar_compare import revised

ALIAS = "choice"
RESULT = HERE / "conditional.json.gz"


def observed(row, p):
    # Project only pre-entry attributes. The fitted rule never has access to path data.
    ex = row["events"].get(p, {})
    signals = {}
    for study in studies(p):
        k = study.key
        e = ex.get(k)
        if e:
            signals[k] = (e["side"], e["risk"], e["reserve"])
    return signals


def inputs(day, universe, signals, k):
    side, risk, reserve = signals[k]
    t = (int(day[5:7]) - 1) * math.pi / 6
    return (
        1.0,
        *[signals.get(v, (0,))[0] for v in universe],
        *[int(k == v) for v in universe],
        side,
        math.sin(t),
        math.cos(t),
        risk / prior.limit(prior.START),
        reserve / prior.START,
    )


def affordable(signals):
    return [
        k for k, (_, risk, reserve) in signals.items() if risk <= prior.limit(prior.START) and reserve <= prior.START
    ]


def label(event, cutoff):
    cash = 0
    for case in TRACK:
        path = event["paths"][path_key(case)]
        if isinstance(path, str):
            if path == "unresolved":
                return None
            require(path in ("band", "empty"), "FILL_STATUS")
            continue
        require(path["through"] < cutoff and path["reason"] != "open", "FUTURE_LABEL")
        cash += price(SimpleNamespace(**path), case).net
    return max(-2.0, min(2.0, cash / (len(TRACK) * event["risk"])))


def train(data, p, year):
    universe = tuple(s.key for s in studies(p))
    cutoff = str(year)
    rows = []
    responses = []
    weights = []
    sessions = 0
    require(data and data[-1]["day"][:4] == str(year - 1), "TRAINING_END")
    for row in data:
        d = row["day"]
        require(d < cutoff, "TRAINING_RANGE")
        signals = observed(row, p)
        choices = affordable(signals)
        sessions += bool(choices)
        for k in choices:
            y = label(row["events"][p][k], cutoff)
            if y is None:
                return dict(latest=data[-1]["day"], status="incomplete", coeff=[])
            rows.append(inputs(d, universe, signals, k))
            weights.append(1 / len(choices))
            responses.append(y)
    logged = dict(latest=data[-1]["day"], sessions=sessions, examples=len(rows), coeff=[], status="sparse")
    if sessions < 30:
        return logged
    matrix = np.asarray(rows, dtype=np.float64)
    product = matrix.T * np.asarray(weights)
    beta = np.linalg.solve(product @ matrix + 20 * np.eye(matrix.shape[1]), product @ np.asarray(responses))
    require(np.isfinite(beta).all() and abs(sum(weights) - sessions) < 1e-6, "COEFFICIENTS")
    logged.update(status="fitted", coeff=np.round(beta, 10).tolist())
    return logged


def select(day, p, signals, fit):
    require(fit["latest"] < day[:4], "HOLDOUT_LEAK")
    choices = affordable(signals)
    if not choices or not fit["coeff"]:
        return None, None
    universe = tuple(s.key for s in studies(p))
    scores = {
        k: round(sum(a * b for a, b in zip(inputs(day, universe, signals, k), fit["coeff"], strict=True)), 10)
        for k in choices
    }

    def order(k):
        return (signals[k][1], k)

    chosen = min((k for k in scores if scores[k] > 0), key=lambda k: (-scores[k], *order(k)), default=None)
    return chosen, min(choices, key=order)


def replace_series(data, p, selections):
    return [
        dict(day=v["day"], events={p: {ALIAS: v["events"][p][k]} if k else {}})
        for v in data
        if v["day"] >= "2023"
        for k in (selections[v["day"]],)
    ]


def score(raw, finer, p, choices):
    out = {}
    for name, source in (("quarter", raw), ("five", finer)):
        data = replace_series(source, p, choices)
        out[name] = {case: operate(data, p, ALIAS, case=case).metric for case in TRACK}
    return out


def run(check=False):
    raw, _ = archive_series()
    finer = revised(raw, read(HERE / "subbar-edits.json.gz"))
    results = {}
    for p in PRODUCTS:
        fits = {str(y): train([r for r in raw if r["day"] < str(y)], p, y) for y in prior.YEARS[2:]}
        selected, reference = {}, {}
        for row in raw:
            d = row["day"]
            if d >= "2023":
                selected[d], reference[d] = select(d, p, observed(row, p), fits[d[:4]])
        results[p] = dict(
            fits=fits,
            selected=score(raw, finer, p, selected),
            reference=score(raw, finer, p, reference),
            proposals=sum(bool(v) for v in selected.values()),
            possible=sum(bool(v) for v in reference.values()),
        )
    publish(RESULT, results, check)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
