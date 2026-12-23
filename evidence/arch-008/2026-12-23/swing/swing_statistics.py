"""Registered temporal checks. No fees, allocation, month or strategy parameter is fitted here."""

from __future__ import annotations
from math import ceil
import numpy as np
from swing_base import PRODUCTS, SCOPES, CASES, YEARS, require
from swing_rules import POOLS
from swing_book import score

DRAWS = 50_000
WIDTHS = (10, 20)
ALL_TESTS = 300
EXTRA = ("consensus", "own", "external")
FAMILY = {"fixed": 240, "consensus": 20, "own": 20, "external": 20}
TRADE_CASES = tuple(k for k in CASES if k != "reverse")


def lower_bound(values, width, seed, family, draws=DRAWS):
    """Circular block sample with a truncated final block. Exact empirical ranks, all cash days included."""
    n = len(values)
    require(n >= width > 0 and draws >= 20 and family > 0, "BOOT_SETUP")
    a = np.array(values, dtype=np.int64)
    prefix = np.r_[0, np.cumsum(np.r_[a, a[:width]])]
    blocks, last = divmod(n, width)
    full = prefix[width : width + n] - prefix[:n]
    tail = prefix[last : last + n] - prefix[:n]
    out = np.empty(draws, dtype=np.int64)
    random = np.random.default_rng(np.random.SeedSequence(seed))
    for pos in range(0, draws, 500):
        take = min(500, draws - pos)
        starts = random.integers(n, size=(take, blocks + 1))
        out[pos : pos + take] = full[starts[:, :-1]].sum(axis=1) + tail[starts[:, -1]]
    out.sort()

    def quant(cases):
        return int(out[ceil(draws / (20 * cases)) - 1])

    return dict(
        width=width,
        draws=draws,
        low=quant(1),
        corrected=quant(family),
        joint=quant(ALL_TESTS),
        below=int(np.count_nonzero(out <= 0)),
    )


def resample(product, scope, rule, style, values):
    if sum(values) <= 0:
        return []
    seq = POOLS[product] + EXTRA
    params = [20261223, PRODUCTS.index(product), SCOPES.index(scope), seq.index(rule)]
    return [lower_bound(values, w, params + [w], FAMILY[style]) for w in WIDTHS]


def total_years(metric, first, last=2026):
    return sum(v for y, v in metric["annual"].items() if first <= int(y) <= last)


def total_trades(metric, first, last=2026):
    return sum(v for y, v in metric["counts"].items() if first <= int(y) <= last)


def screening(metrics, scope, style, bounds):
    """An empty or unprofitable series cannot be upgraded by a favorable diagnostic."""
    fixed = style in ("fixed", "consensus")
    a = metrics["base"]
    years = a["annual"]
    expected = YEARS if fixed else YEARS[2:]
    require(sorted(years) == list(map(str, expected)), "SCREEN_YEARS")
    checks = {
        "sample": a["trades"] >= (30 if fixed else 20),
        "years": sum(x > 0 for x in years.values()) >= (5 if fixed else 3),
        "ending": min(years["2025"], years["2026"]) > 0,
        "without_three": a["ex3"] > 0,
        "direction": a["net"] > metrics["reverse"]["net"],
        "funded": all(not metrics[c]["margin_call"] for c in TRADE_CASES),
        "budget": scope == "one" or all(not metrics[c]["breach"] and not metrics[c]["over_cap"] for c in TRADE_CASES),
    }
    if fixed:
        checks.update(
            frequency=min(a["counts"].values()) >= 2 and total_trades(a, 2025) >= 10,
            halves=sum(v > 0 for v in a["halves"].values()) >= 7,
            periods=min(total_years(a, 2021, 2023), years["2024"], total_years(a, 2025)) > 0,
            stress_test=total_years(metrics["stress"], 2025) > 0,
            concentration=max(years.values()) * 5 <= 3 * a["net"] and a["net"] > 0,
        )
    for scenario in TRADE_CASES:
        checks[scenario] = metrics[scenario]["net"] > 0
    pre = all(checks.values())
    complete = tuple(q["width"] for q in bounds) == WIDTHS
    checks.update(
        blocks=complete and min(q["low"] for q in bounds) > 0,
        family=complete and min(q["corrected"] for q in bounds) > 0,
        simultaneous=complete and min(q["joint"] for q in bounds) > 0,
    )
    return dict(
        pre=pre,
        nominal=pre and checks["blocks"],
        family=pre and checks["family"],
        strong=all(checks.values()),
        failed=[k for k, v in checks.items() if not v],
    )


def stage_test(books, metrics, scope, key):
    """Diagnostic for a single 2023-frozen choice. An unallocated slot counts as idle, never a successful test."""
    base = books["base"]
    require(base.days[0][:4] == "2024", "STAGE_START")
    subset = [r for r in base.orders if base.days[r.begin][:4] >= "2025"]
    a = metrics["base"]
    stress = metrics["stress"]
    delayed = metrics["delay"]
    t = total_years(a, 2025)
    recent_max = max([0] + [r.priced.net for r in subset])
    validation = bool(key and min(x["annual"]["2024"] for x in (a, stress, delayed)) > 0)
    passed = bool(
        validation
        and len(subset) >= 10
        and t > recent_max
        and min(a["annual"]["2025"], a["annual"]["2026"], total_years(stress, 2025), total_years(delayed, 2025)) > 0
        and all(not metrics[c]["margin_call"] and (scope == "one" or not metrics[c]["breach"]) for c in TRADE_CASES)
    )
    return dict(
        key=key,
        validation=validation,
        trades=len(subset),
        net=t,
        stress=total_years(stress, 2025),
        delay=total_years(delayed, 2025),
        ex1=t - recent_max,
        diagnostic=passed,
    )


def weakest(metrics):
    return min(metrics[c]["score"] for c in ("base", "stress", "delay"))


def display_key(p, values):
    """Descriptive comparison only. The walk choices are frozen in a different module."""
    available = [k for k in POOLS[p] if values[k]["metrics"]["base"]["trades"]]
    return max(available, key=lambda k: weakest(values[k]["metrics"]), default=None)


def pool_pnl(daily, begin, capital):
    """No margin sharing between equal-sized subaccounts. Include idle dates as zero."""
    by_day = {}
    for d, change in daily.items():
        if int(d[:4]) >= begin:
            by_day[d] = change
    require(by_day and len(next(iter(by_day))) == 10, "POOL_SERIES")
    peak = value = capital
    dd = 0
    annual = {}
    for d, change in sorted(by_day.items()):
        value += change
        peak = max(peak, value)
        dd = max(dd, peak - value)
        annual[d[:4]] = annual.get(d[:4], 0) + change
    return dict(
        net=value - capital,
        annual=annual,
        dd=dd,
        pct=round((value - capital) * 100 / capital, 6),
        score=round(score(list(by_day.values())), 10),
    )
