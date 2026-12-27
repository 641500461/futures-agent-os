"""Conditional timing and selection diagnostics, no optimization or trading authority."""

from __future__ import annotations

import argparse
from collections import defaultdict
from types import SimpleNamespace

import numpy as np

from focus_rules import HOG, PP, CU, PRODUCTS, ANCHOR, PLAN, YEARS, HERE, KEYS, src, require, read, publish, source
from focus_walk import Panel, load_until, panel
from focus_eval import RESULT, BOTH, OFFSET
from spread_account import operate, identity
from spread_eval import validate_book
from cashbook import price

N = 4999
PARENTS = {HOG: "H0", PP: "F1", CU: "C0"}
LABELS = ("signal", "sell", "buy", "parent")
OUTPUT = HERE / "placebo.json"
require(PLAN["attribution"]["falsification"].find(str(N)) >= 0, "REPLICATIONS")


def events(x, p, anchor=None):
    subset = x.tables[(anchor or ANCHOR[p])[0]]
    control = x.tables[PARENTS[p]]
    require(all(not q or q == parent for q, parent in zip(subset, control, strict=True)), "NESTED")
    return [(i, event, bool(subset[i])) for i, event in enumerate(control) if event]


def assignments(days, entries, p, n):
    """Observe first four columns. Preserve signal side by year in a direction or a filter placebo."""
    a = len(entries)
    shift = len(LABELS)
    out = np.zeros((a, shift + 2 * n), np.int8)
    grouped = defaultdict(list)
    directional = defaultdict(list)
    for j, (i, event, passed) in enumerate(entries):
        tag = days[i][:4]
        side = event["side"]
        if passed:
            out[j, :3] = (side, -1, 1)
            directional[tag].append(j)
        out[j, 3] = side
        grouped[tag, side].append(j)
    random = np.random.default_rng([20261227, PRODUCTS.index(p)])
    for ix in directional.values():
        # Independently permute the observed signs inside each year and replicate.
        seed = np.broadcast_to(out[ix, 0], (n, len(ix)))
        draws = random.permuted(seed, axis=1)
        require(np.all(draws.sum(axis=1) == sum(map(int, out[ix, 0]))), "SIDE_COUNTS")
        out[ix, shift : shift + n] = draws.T
    for ix in grouped.values():
        seed = np.broadcast_to(out[ix, 0], (n, len(ix)))
        draws = random.permuted(seed, axis=1)
        require(np.all(np.count_nonzero(draws, axis=1) == np.count_nonzero(out[ix, 0])), "TIMING_COUNTS")
        out[ix, shift + n :] = draws.T
    return out


def replay(entries, matrix, tier, case):
    """An active fill reserves its slot through exit. Later signals cannot use its PnL early."""
    require(len(entries) == len(matrix) and case in BOTH and tier in source.TIERS, "SHAPE")
    size = matrix.shape[1]
    wallet = np.full(size, source.START, np.int64)
    busy = np.full(size, -1, np.int32)
    orders = np.zeros(size, np.int32)
    for (i, e, _), proposal in zip(entries, matrix, strict=True):
        if e["risk"] > tier * 100:
            continue
        # The 1% and 10k ceilings are weakly looser for every registered tier.
        admitted = (i > busy) & (wallet >= e["reserve"]) & (wallet * tier >= e["risk"] * 1_000_000)
        for side in (-1, 1):
            path = e["paths"]["base" if side == e["side"] else "reverse"]
            if isinstance(path, str):
                require(path in ("band", "empty"), "UNPRICED")
                continue
            costed = price(SimpleNamespace(**path), case)
            chosen = admitted & (proposal == side)
            orders[chosen] += 1
            busy[chosen] = i + len(costed.pnl) - 1
            wallet[chosen] += costed.net
    return wallet - source.START, orders


def scalar(days, entries, assignments, tier, case):
    table = [False] * len(days)
    for (i, e, _), value in zip(entries, assignments, strict=True):
        if value:
            path = e["paths"]["base" if value == e["side"] else "reverse"]
            table[i] = dict(e, side=int(value), paths={"base": path})
    b = operate(Panel(tuple(days), {"control": tuple(table)}), case, "control", tier)
    validate_book(b, case)
    require(not b.incomplete, "INCOMPLETE")
    return b.metric


def reference(control, net, orders):
    n = len(net)
    ordered = np.sort(net)
    lower = int(np.count_nonzero(net < control))
    equal = int(np.count_nonzero(net == control))
    return dict(
        lower=lower,
        equal=equal,
        higher=n - lower - equal,
        tail=(1 + n - lower) / (1 + n),
        cash={str(p): int(ordered[(n - 1) * p // 100]) for p in (5, 25, 50, 75, 95)},
        sample=n,
        typical_count=int(np.median(orders)),
    )


def diagnose(x, p, result, pace, n=N, *, anchor=None):
    key, tier = anchor or ANCHOR[p]
    assert key in KEYS[p]
    rows = events(x, p, anchor)
    mask = assignments(x.days, rows, p, n)
    all_cases = {}
    for block, offset in (("metrics", 0), ("recent", OFFSET)):
        subrows = [(i - offset, e, v) for i, e, v in rows if i >= offset]
        groups = mask[len(rows) - len(subrows) :]
        info = dict(triggers=len(subrows), selected=sum(int(s) for _, _, s in subrows), scenarios={})
        for case in BOTH:
            net, count = replay(subrows, groups, tier, case)
            checks = {}
            for col in sorted({*range(5), 4 + n // 2, 3 + n, 4 + n, 4 + 3 * n // 2, 3 + n * 2}):
                m = scalar(x.days[offset:], subrows, groups[:, col], tier, case)
                require((m["net"], m["trades"]) == (net[col], count[col]), "SCALAR_CONTROL")
                if col < len(LABELS):
                    checks[LABELS[col]] = {
                        k: m[k] for k in ("trades", "net", "ex3", "annual", "dd", "breach", "winrate", "factor", "long")
                    }
            for name, arm in (("signal", key), ("parent", PARENTS[p])):
                expected = result["accounts"][identity(arm, tier)][block][case]
                require(all(expected[k] == v for k, v in checks[name].items()), "REALIZED_ARM")
            checks["direction"] = reference(net[0], net[4 : 4 + n], count[4 : 4 + n])
            checks["filter"] = reference(net[0], net[4 + n :], count[4 + n :])
            info["scenarios"][case] = checks
            if pace:
                pace.pace()
        all_cases[block] = info
    return dict(parent=PARENTS[p], anchor=key, tier=tier, **all_cases)


def run(check=False):
    history = load_until(YEARS[-1] + 1)
    results = read(RESULT)["products"]
    pace = src.Pacer()
    body = {p: diagnose(panel(history, p), p, results[p], pace) for p in PRODUCTS}
    publish(OUTPUT, body, check)
    print("conditional replications", len(PRODUCTS) * 2 * 2 * 2 * N)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
