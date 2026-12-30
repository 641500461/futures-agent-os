"""Synchronous circular blocks preserve the same market dates for every competing ledger."""

from __future__ import annotations
from math import ceil
import numpy as np
from medium_source import CASES, require
from swing_statistics import screening

WIDTHS = (10, 20, 40)
DRAWS = 100000
FAMILY = 220
WIDER = 1000


def synchronized(paths, width, draws=DRAWS):
    if not paths:
        return {}
    n = len(next(iter(paths.values())))
    require(n >= width > 0 and draws >= 20 * WIDER and all(len(t) == n for t in paths.values()), "BLOCK_WINDOW")
    keys = list(paths)
    x = np.asarray(list(paths.values()), dtype=np.int64).T
    prefix = np.vstack((np.zeros(len(keys), dtype=np.int64), np.cumsum(np.vstack((x, x[:width])), axis=0)))
    whole, last = divmod(n, width)
    blocks = prefix[width : width + n] - prefix[:n]
    tail = prefix[last : last + n] - prefix[:n]
    random = np.random.default_rng([20261224, 73, width])
    # Small batches keep random-access arrays local. The stream is identical regardless of the number of books.
    sampled = np.empty((draws, len(keys)), dtype=np.int64)
    for i in range(0, draws, 64):
        size = min(draws - i, 64)
        indices = random.integers(n, size=(size, whole + 1))
        sampled[i : i + size] = blocks[indices[:, :-1]].sum(axis=1) + tail[indices[:, -1]]
    sampled.sort(axis=0)
    result = {}
    for k, identity in enumerate(keys):

        def quant(scope, k=k):
            return int(sampled[ceil(draws / (20 * scope)) - 1, k])

        result[identity] = dict(
            width=width,
            draws=draws,
            low=quant(1),
            corrected=quant(FAMILY),
            joint=quant(WIDER),
            below=int(np.count_nonzero(sampled[:, k] <= 0)),
        )
    return result


def gate(metrics, bounds):
    require(set(metrics) == set(CASES), "CASES")
    prior = screening(metrics, "budget", "fixed", [])
    not_economic = {"blocks", "family", "simultaneous"}
    failed = [k for k in prior["failed"] if k not in not_economic]
    extra = {
        "stress_ex3": metrics["stress"]["ex3"] > 0,
        "quarter": metrics["quarter"]["net"] > 0,
        "quarter_risk": not any(metrics["quarter"][k] for k in ("breach", "margin_call", "over_cap")),
    }
    failed.extend(k for k, v in extra.items() if not v)
    economic = not failed
    full = tuple(r["width"] for r in bounds) == WIDTHS
    out = dict(economic=economic)
    for k, level in (("low", "individual"), ("corrected", "family"), ("joint", "strong")):
        passes = full and all(r[k] > 0 for r in bounds)
        out[level] = economic and passes
        if not passes:
            failed.append(level)
    out["failed"] = failed
    require(out["strong"] == (not failed), "INCONSISTENT")
    return out


def compare(a, b):
    difference = a["net"] - b["net"]
    gross = a["gross"] - b["gross"]
    saved = b["fee"] + b["slip"] - a["fee"] - a["slip"]
    require(difference == gross + saved, "COST_WEDGE")
    return dict(gross=gross, cost_saved=saved, net=difference, trades=a["trades"] - b["trades"])
