"""Historical selection risk. Use shared contiguous dates and keep rejected trials."""

from __future__ import annotations

from math import ceil
import numpy as np
from spread_source import DAYS, PRODUCTS, TIERS, require
from spread_signals import STATS, CASES, KEYS
from swing_statistics import screening

FAMILY = STATS["family"]
WIDER = STATS["wider"]
DRAWS = STATS["draws"]
WIDTHS = tuple(STATS["widths"])
SEED = STATS["seed"]
require(FAMILY == len(PRODUCTS) * (1 + len(KEYS) * len(TIERS)) and DRAWS >= 20 * WIDER > 20 * FAMILY, "CORRECTION")
require(DRAWS == 200000 and WIDTHS == (10, 20, 40) and FAMILY == 730 and WIDER == 2000, "PRESPECIFIED")


def synchronized(paths, width, draws=DRAWS, family=FAMILY, wider=WIDER, pace=None, columns=28):
    """Stream identical indices in column groups. Circular blocks, truncated last block, exact empirical ranks."""
    if not paths:
        return {}
    keys = list(paths)
    n = len(paths[keys[0]])
    require(n >= width > 0 and all(len(a) == n for a in paths.values()), "CALENDAR")
    require(draws >= 20 * wider >= 20 * family >= 20 and columns >= 1, "TAIL_RANK")
    ranks = [ceil(draws / (20 * t)) - 1 for t in (1, family, wider)]
    whole, last = divmod(n, width)
    result = {}
    for start in range(0, len(keys), columns):
        subset = keys[start : start + columns]
        src = np.ascontiguousarray(np.asarray([paths[key] for key in subset], dtype=np.int64).T)
        prefix = np.vstack((np.zeros(len(subset), np.int64), np.vstack((src, src[:width])).cumsum(axis=0)))
        parts = prefix[width : width + n] - prefix[:n]
        tail = prefix[last : last + n] - prefix[:n]
        random = np.random.default_rng([*SEED, width])
        samples = np.empty((draws, len(subset)), np.int64)
        for i in range(0, draws, 160):
            size = min(160, draws - i)
            index = random.integers(n, size=(size, whole + 1))
            samples[i : i + size] = parts[index[:, :-1]].sum(axis=1) + tail[index[:, -1]]
            if pace and not i % 6400:
                pace.pace()
        for j, key in enumerate(subset):
            values = samples[:, j]
            low, corr, wide = np.partition(values, ranks)[ranks]
            result[key] = dict(
                width=width,
                draws=draws,
                low=int(low),
                corrected=int(corr),
                joint=int(wide),
                below=int(np.count_nonzero(values <= 0)),
            )
        del samples, values
        if pace:
            pace.pace()
    return result


def blocks(all_series, pace=None):
    """Reuse equal paths without reducing the registered comparison count."""
    unique = {}
    mapping = {}
    for label, net in all_series.items():
        require(len(net) == len(DAYS), "SYNCHRONOUS_DATES")
        if sum(net) > 0:
            values = tuple(net)
            mapping[label] = unique.setdefault(values, len(unique))
    data = {v: k for k, v in unique.items()}
    grouped = [synchronized(data, width, pace=pace) for width in WIDTHS]
    return {key: [item[mapping[key]] for item in grouped] if key in mapping else [] for key in all_series}


def grade(metrics, bounds, walk=False):
    require(set(metrics) == set(CASES), "MISSING_SCENARIO")
    prior = screening(metrics, "budget", "own" if walk else "fixed", [])
    excluded = {"blocks", "family", "simultaneous"}
    failed = [k for k in prior["failed"] if k not in excluded]
    extra = {
        "stress_ex3": metrics["stress"]["ex3"] > 0,
        "quarter": metrics["quarter"]["net"] > 0,
        "quarter_risk": not any(metrics["quarter"][k] for k in ("over_cap", "breach", "margin_call")),
        "missing": not any(m["incomplete"] for m in metrics.values()),
    }
    failed.extend(k for k, v in extra.items() if not v)
    economic = not failed
    leg = metrics["legging"]
    if leg["net"] <= 0:
        failed.append("legging")
    if any(leg[k] for k in ("over_cap", "breach", "margin_call")):
        failed.append("legging_risk")
    tradable = not failed
    complete = tuple(v["width"] for v in bounds) == WIDTHS
    flags = {"economic": economic, "executable": tradable}
    for level, k in (("individual", "low"), ("family", "corrected"), ("strong", "joint")):
        passes = complete and min(r[k] for r in bounds) > 0
        flags[level] = tradable and passes
        if not passes:
            failed.append(level)
    require(flags["strong"] == (not failed), "SCREEN_LEVELS")
    flags["failed"] = failed
    return flags
