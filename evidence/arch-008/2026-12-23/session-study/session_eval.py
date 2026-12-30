"""Cross-year and slippage screens. The two older positive controls are not in this search."""

from __future__ import annotations
import argparse
from collections import Counter
from types import SimpleNamespace
import numpy as np
from session_source import PRODUCTS, STUDY, SPEC, SIGNS, CASES, prior, require, publish, read
from session_ledger import ALL, FIXED, books_for, arm, tape
from session_learning import forecasts, locked
from session_paths import unpack
from cashbook import price
from swing_statistics import screening, WIDTHS, TRADE_CASES

DRAWS = 100000
GROUP = SPEC["fixed"] + SPEC["adaptive"]
WIDER = 1000
CHOSEN = "annual_choice"
RESULT = STUDY / "results.json.gz"


def quantiles(series, width, seed, draws=DRAWS):
    """Circular moving block bootstrap, with final block shortened to preserve each exact daily sample size."""
    n = len(series)
    require(n >= width > 0 and draws >= 20 * WIDER, "BOOTSTRAP")
    a = np.asarray(series, dtype=np.int64)
    whole, last = divmod(n, width)
    cumulative = np.r_[0, np.cumsum(np.r_[a, a[:width]])]

    def totals(k):
        return cumulative[k : k + n] - cumulative[:n]

    full = totals(width)
    tail = totals(last)
    out = np.empty(draws, dtype=np.int64)
    rand = np.random.default_rng(np.random.SeedSequence(seed))
    for start in range(0, draws, 256):
        size = min(draws - start, 256)
        indices = rand.integers(n, size=(size, whole + 1))
        out[start : start + size] = full[indices[:, :-1]].sum(axis=1) + tail[indices[:, -1]]
    out.sort()

    def value(k):
        return int(out[prior.ceil(draws, 20 * k) - 1])

    return dict(
        width=width, draws=draws, low=value(1), corrected=value(GROUP), joint=value(WIDER), below=int((out <= 0).sum())
    )


def gates(metrics, kind, bounds):
    require(kind in ("fixed", "ridge", "annual"), "UNKNOWN_CLASS")
    a = metrics["base"]
    base = screening(metrics, "budget", "fixed" if kind == "fixed" else "own", bounds)
    extra = {
        "complete": not any(v["incomplete"] for v in metrics.values()),
        "stress_ex3": metrics["stress"]["ex3"] > 0,
    }
    if kind != "fixed":
        extra.update(
            frequency=min(a["counts"].values()) >= 2,
            stress_test=sum(metrics["stress"]["annual"][y] for y in ("2025", "2026")) > 0,
        )
    failed = [*base["failed"], *[k for k, v in extra.items() if not v]]
    if kind == "annual":
        failed.append("diagnostic")
    gate = {
        name: base[name] and all(extra.values()) and kind != "annual" for name in ("pre", "nominal", "family", "strong")
    }
    gate["failed"] = failed
    require(gate["strong"] == (not failed), "DECISION")
    return gate


def assess(p, tag, kind, group, signals, boot=True):
    m = {k: b.metric for k, b in group.items()}
    require(set(m) == set(CASES) and all(v["over_cap"] == 0 for v in m.values()), "REPLAY_SET")
    a = m["base"]
    costs_total = a["fee"] + a["slip"]
    dates = a["annual"]
    if kind != "annual" and boot and a["net"] > 0 and not a["incomplete"]:
        params = [20261223, 1443, PRODUCTS.index(p), list(ALL).index(tag)]
        bounds = [quantiles(group["base"].net, w, params + [w]) for w in WIDTHS]
    else:
        bounds = []
    counts = Counter(a["stages"])
    occupied = signals - sum(counts[k] for k in ("budget", "capital", "trades", "band", "empty", "unresolved"))
    require(0 <= occupied <= counts["occupied"] + counts["halted"], "SIGNAL_COUNTS")
    worst_cut = a["net"] - max(dates.values())
    require(
        costs_total >= 0 and all(v["net"] == v["gross"] - v["fee"] - v["slip"] - v["penalty"] for v in m.values()),
        "SCENARIO_BALANCE",
    )
    return dict(
        tag=tag,
        kind=kind,
        metrics=m,
        test=gates(m, kind, bounds),
        bounds=bounds,
        signals=signals,
        blocked_by_position=occupied,
        omit_best_year=worst_cut,
        positive_years=sum(v > 0 for v in dates.values()),
        min_pressure=min(m[c]["net"] for c in TRADE_CASES),
    )


def calculate(p, rows, plan, tag, cases=CASES):
    if tag == CHOSEN:
        choices = {y: ALL.get(m["choice"]["selected"]) for y, m in plan.items()}
        data = [v for v in rows if v[0][:4] >= "2023"]
        book, signals = books_for(p, data, choices, cases=cases)
        return "annual", book, signals, {}
    key = ALL[tag]
    if key in FIXED:
        book, signals = books_for(p, rows, key, cases=cases)
        return "fixed", book, signals, {}
    data = [v for v in rows if v[0][:4] >= "2023"]
    votes, scores = forecasts(data, key, plan)
    book, signals = books_for(p, data, key, votes, cases)
    return "ridge", book, signals, scores


def equal_entries(p, rows, policy, book):
    """Counterfactual 14:50 flattening on the exact swing entries. No additional trades after flattening."""
    require(policy in FIXED and policy.slot < 2 and not policy.flat, "SAME_ENTRY_RULE")
    exits = []
    for trade in book.orders:
        require(trade.side in SIGNS, "BAD_SIDE")
        value = arm(rows[trade.begin][3][policy.slot], trade.side)
        path = unpack(p, book.days, trade.begin, value, 4)
        require(isinstance(path, dict) and path["start"] == trade.leg.start and len(path["marks"]) == 1, "SAME_OPEN")
        alt = price(SimpleNamespace(**path), "base")
        require(alt.fee_in == trade.priced.fee_in and alt.slip_in == trade.priced.slip_in, "OPEN_CHARGE")
        exits.append((trade.priced.net, alt.net))
    wave = sum(s for s, f in exits)
    flat = sum(f for s, f in exits)
    require(wave == book.metric["net"], "ALL_ENTRIES")
    return dict(
        trades=len(exits),
        overnight=book.metric["overnight_trades"],
        wave=wave,
        flat=flat,
        diff=wave - flat,
        improved=sum(a > b for a, b in exits),
        worse=sum(a < b for a, b in exits),
        same=sum(a == b for a, b in exits),
    )


def market(p, rows, plan, boot=True):
    decisions = {}
    hold = {}
    for tag in [*ALL, CHOSEN]:
        kind, books, signals, _ = calculate(p, rows, plan, tag)
        result = assess(p, tag, kind, books, signals, boot)
        decisions[tag] = result
        if kind == "fixed" and ALL[tag].slot < 2 and not ALL[tag].flat:
            hold[tag] = equal_entries(p, rows, ALL[tag], books["base"])
    return dict(records=decisions, holding=hold)


def results():
    return read(RESULT)


def run(check=False):
    output = {}
    for p in PRODUCTS:
        output[p] = market(p, tape(p), locked(p))
        print("verified" if check else "computed", p, flush=True)
    publish(RESULT, output, check)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    run(a.parse_args().check)
