"""Locked shortlisting, validation, multiple-comparison check and descriptive follow-up."""

from __future__ import annotations
from math import ceil
import numpy as np

from pack import unpack, evaluate
from sources import PRODUCTS, require
from signals import BOOK

GROUPS = ("intraday", "overnight", "swing")
DRAWS = 20000
BLOCKS = (10, 20)
ALPHA = 0.05 / len(PRODUCTS)
SEED = 20261222


def bootstrap(values, product, width, draws=DRAWS):
    """Circular block bootstrap; zero-position days are sampled too. Returns fen over the full test."""
    n = len(values)
    require(n >= width and 0 < width and product in PRODUCTS, "BOOTSTRAP_LENGTH")
    rng = np.random.default_rng(np.random.SeedSequence([SEED, PRODUCTS.index(product), width]))
    a = np.array(values, dtype=np.int64)
    acc = np.r_[0, np.cumsum(np.r_[a, a[:width]])]
    q, r = divmod(n, width)
    blocks = acc[width : width + n] - acc[:n]
    partial = acc[r : r + n] - acc[:n]
    counts = []
    for i in range(0, draws, 1000):
        start = rng.integers(n, size=(min(1000, draws - i), q + 1))
        counts.extend((blocks[start[:, :q]].sum(1) + partial[start[:, q]]).tolist())
    counts.sort()
    return dict(
        block=width,
        draws=draws,
        low=counts[max(0, ceil(draws * ALPHA) - 1)],
        low95=counts[ceil(draws * 0.05) - 1],
        nonpositive=sum(x <= 0 for x in counts),
    )


def quality(health):
    n = health["days"]
    return bool(
        n
        and health["full_days"] >= 0.99 * n
        and health["daily_context"] >= 0.85 * n
        and health["irregular_nights"] <= 0.01 * n
        and not health["broken_links"]
    )


def positive(m):
    return m["valid"] and m["net"] > 0


def review(code, results, fit):
    """Annual samples in development. Validation candidates must also survive slower entry and 2 ticks."""
    base = results["base"]
    main = [results[k] for k in ("base", "double", "later", "stress", "combined")]
    swing = BOOK[code].group == "swing"
    enough = base["trades"] >= max(8 if swing else 16, ceil(base["days"] * (0.035 if swing else 0.07)))
    if swing:
        enough = enough and base["intervals"] >= 0.12 * base["days"]
    years = base["annual"]
    consistent = sum(n > 0 for n in years.values()) >= ceil(0.6 * len(years))
    clean = all(a["valid"] and not a["issues"].get("partial_source", 0) for a in main)
    tests = dict(
        complete=clean,
        sample=enough,
        base=positive(base),
        double=positive(results["double"]),
        later=positive(results["later"]),
    )
    if fit:
        tests["consistent_years"] = consistent
    # These dimensionless quantities rank candidates and have no inferential role.
    score = min(base["score"], results["double"]["score"], results["later"]["score"])
    return dict(
        code=code,
        group=BOOK[code].group,
        pass_screen=all(tests.values()),
        failed=[k for k, b in tests.items() if not b],
        complete=clean,
        enough=enough,
        base_positive=positive(base),
        score=score,
        pressure=results["stress"]["score"],
        robust_cost=positive(results["stress"]) and positive(results["combined"]),
    )


def training_key(x):
    return (
        x["pass_screen"],
        x["complete"],
        x["enough"],
        x["base_positive"],
        x["robust_cost"],
        x["score"],
        x["pressure"],
    )


def validation_key(f, c):
    return (
        f["pass_screen"] and c["pass_screen"],
        f["complete"] and c["complete"],
        f["enough"] and c["enough"],
        f["base_positive"] and c["base_positive"],
        f["pass_screen"],
        c["pass_screen"],
        f["robust_cost"] and c["robust_cost"],
        min(f["score"], c["score"]),
        f["score"] + c["score"],
    )


def statistics(ledgers):
    return {k: v.metrics for k, v in ledgers.items()}


def score_candidates(p, data, codes, fit):
    scores, stats = {}, {}
    for code in codes:
        _, ls = evaluate(p, data, code)
        measures = statistics(ls)
        stats[code] = measures
        scores[code] = review(code, measures, fit)
    return scores, stats


def top_groups(scores):
    return {g: max((v for v in scores.values() if v["group"] == g), key=training_key) for g in GROUPS}


def rolling(p, receipt, timer=None):
    """Separate, non-selective diagnostics. Train on a calendar prefix, flatten, evaluate the next year."""
    rows = []
    for y in (2021, 2022, 2023):
        before = unpack(p, receipt, hi=f"{y - 1}-12-31")
        if len(before[0]) < 400:
            continue
        scores, _ = score_candidates(p, before, receipt["signals"], True)
        leader = max(scores.values(), key=training_key)
        following = unpack(p, receipt, lo=f"{y}-01-01", hi=f"{y}-12-31")
        if not following[0]:
            continue
        code = leader["code"]
        _, out = evaluate(p, following, code)
        rows.append(
            dict(
                year=y,
                code=code,
                qualified=leader["pass_screen"],
                days=len(following[0]),
                trades=out["base"].metrics["trades"],
                net=out["base"].metrics["net"],
                stress=out["stress"].metrics["net"],
            )
        )
        if timer:
            timer.pace()
    return rows


def development(p, receipt, timer=None):
    scores, measures = score_candidates(p, unpack(p, receipt), receipt["signals"], True)
    ok = quality(receipt["quality"])
    leaders = top_groups(scores)
    return dict(
        quality=receipt["quality"],
        source_ok=ok,
        screen=scores,
        leaders=leaders,
        compared=len(scores),
        qualified=sum(r["pass_screen"] for r in scores.values()),
        walk=rolling(p, receipt, timer),
    ), measures


def validation(p, receipt, train):
    scores, stats = score_candidates(p, unpack(p, receipt), receipt["signals"], False)
    require(set(scores) == {v["code"] for v in train["leaders"].values()}, "WRONG_CHALLENGER")
    f = train["screen"]
    best = max(scores, key=lambda c: validation_key(f[c], scores[c]))
    ok = quality(receipt["quality"])
    passed = train["source_ok"] and ok and f[best]["pass_screen"] and scores[best]["pass_screen"]
    return dict(
        quality=receipt["quality"],
        source_ok=ok,
        screen=scores,
        choice=best,
        qualified=passed,
        fit_failed=f[best]["failed"],
        check_failed=scores[best]["failed"],
    ), stats


def holdout_checks(code, metrics, bounds, prerequisite, health):
    """A strong subset result is never used to skip another failed gate."""
    a = metrics["base"]
    n = 18 if BOOK[code].group == "swing" else 30
    minimum = 4 if BOOK[code].group == "swing" else 10
    primary = [metrics[k] for k in ("base", "later", "double", "stress", "combined")]
    valid = all(v["valid"] and not v["issues"].get("partial_source", 0) for v in primary)
    flip = metrics["opposite"]
    return dict(
        development=prerequisite,
        coverage=quality(health),
        complete=valid,
        sample=(a["trades"] >= n and len(a["half_trades"]) == 3 and min(a["half_trades"].values()) >= minimum),
        net=positive(a),
        all_halves=len(a["half"]) == 3 and all(v > 0 for v in a["half"].values()),
        quarters=sum(v > 0 for v in a["quarter"].values()) >= 4,
        double=positive(metrics["double"]),
        delayed=positive(metrics["later"]),
        stress=positive(metrics["stress"]),
        combined=positive(metrics["combined"]),
        best_days=a["trimmed"] > 0,
        largest_trade=positive(a) and a["net"] > a["best"],
        thin=a["thin_adjusted"] > 0,
        opposite=bool(flip["valid"] and a["valid"] and a["net"] > flip["net"]),
        simultaneous_lower=len(bounds) == len(BLOCKS) and all(v["low"] > 0 for v in bounds),
    )


def final_stage(p, receipt, check, seen=False):
    code = check["choice"]
    require([code] == receipt["signals"], "RESELECTION")
    _, ls = evaluate(p, unpack(p, receipt), code, controls=True)
    ms = statistics(ls)
    if seen:
        # These dates were already used by earlier work and cannot rescue a failed primary result.
        tests = dict(
            coverage=quality(receipt["quality"]),
            base=positive(ms["base"]),
            stress=positive(ms["stress"]),
            delayed=positive(ms["later"]),
            combined=positive(ms["combined"]),
        )
        bounds = []
    else:
        bounds = [bootstrap(ls["base"].daily, p, k) for k in BLOCKS] if ms["base"]["valid"] else []
        tests = holdout_checks(code, ms, bounds, check["qualified"], receipt["quality"])
    return dict(
        quality=receipt["quality"],
        choice=code,
        passed=all(tests.values()),
        failed=[k for k, v in tests.items() if not v],
        bounds=bounds,
        checks=tests,
    ), {code: ms}
