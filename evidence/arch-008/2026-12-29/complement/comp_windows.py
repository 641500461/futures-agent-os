"""Rolling starts are dependent calendar stress tests. Use only available marks at each cutoff."""

from __future__ import annotations
from collections import defaultdict
import argparse
from comp_rules import HERE, DAYS, FIRST, STARTS, BOTH, HOG, CU, PRIMARY, ANCHOR, prior, src, read, publish, require
from comp_book import build, operate
from comp_eval import POOL
from quality_windows import SIZE, COUNT, OUT as PREVIOUS
from quality_stress import OUT as SHOCKS, marked
from quality_challenge import describe
from protect_labels import content

OUT = HERE / "windows.json.gz"
DELAYS = ("plus5_stress", "plus10_stress", "combined")
SHARE = ("stress", "extra_tick_fixed", "without_hog", "loss_of_best", *DELAYS)
CASES = ("base", *SHARE, "fixed_without", "no_winning_hog", "omit_best_hog")


def position(t, last, case):
    """A closing allowance based on the recorded opening charge and cutoff tick, never a future fill."""
    if t.end < SIZE:
        return t.priced.net, 0
    tick = prior.ss.grid(t.signal.p, last) * prior.ss.costs(t.signal.p)[0].mult
    fee = t.priced.fee_in * (2 if t.signal.p == CU else 1)
    slip = (t.quantity * (2 if case == "stress" else 1) + t.quantity - 1) * tick
    gross = sum(r[0] for r in t.leg.marks[: SIZE - t.begin])
    return gross - t.priced.fee_in - t.priced.slip_in, fee + slip


def ledger(b, case):
    cash = peak = dd = reserve = 0
    for amt in b.net:
        cash += amt
        peak = max(peak, cash)
        dd = max(dd, peak - cash)
    earned = loss = closed = hog = hog_gain = hog_n = estimated = 0
    for t in b.orders:
        mark, allowance = position(t, b.days[-1], case)
        reserve += allowance
        estimated += mark
        if t.signal.p == HOG:
            hog += mark - allowance
            hog_gain += max(0, mark - allowance)
            hog_n += 1
        if t.end < SIZE:
            closed += 1
            earned += max(0, mark)
            loss += max(0, -mark)
    require(cash == estimated and len(b.days) == SIZE and len(b.orders) - closed <= 1, "CUTOFF")
    return (
        [cash, cash - reserve, closed, len(b.orders) - closed, dd, max(dd, peak - cash + reserve), earned, loss],
        hog,
        hog_gain,
        hog_n,
    )


def window(t, n, i):
    span = i, i + SIZE
    last = DAYS[i + SIZE - 1]

    def run(case="stress", **kw):
        return operate(t, n, case, span=span, audit=False, **kw)

    b = run()
    base = run("base")
    simple = ledger(base, "base")[0]
    stress, hog, profit, num = ledger(b, "stress")
    fixed = stress[1]
    require(fixed == marked(b, last), "MARKS")
    no_hog = run(exclude=HOG)
    summary = dict(
        base=simple[1],
        stress=fixed,
        extra_tick_fixed=marked(b, last, more=1),
        without_hog=marked(no_hog, last),
        fixed_without=fixed - hog,
        no_winning_hog=fixed - profit,
    )
    best = None
    for key, asset in (("loss_of_best", None), ("omit_best_hog", HOG)):
        winner = max(
            (t for t in b.orders if (not asset or t.signal.p == asset) and t.end < SIZE and t.priced.net > 0),
            key=lambda t: t.priced.net,
            default=None,
        )
        if winner is None:
            summary[key] = fixed
        elif winner is best:
            summary[key] = summary["loss_of_best"]
        else:
            miss = run(omit=winner.signal.key)
            require(miss.flow["miss"] == 1, "SKIP")
            summary[key] = marked(miss, last)
        best = winner
    for c in DELAYS:
        summary[c] = marked(run(c), last)
    require(
        set(summary) == set(CASES) and summary["extra_tick_fixed"] <= fixed and summary["no_winning_hog"] <= fixed,
        "COST",
    )
    return summary, [i, *simple], [i, *stress], num


def summarize(values, lo, control):
    d = describe(values[lo:])
    least = values.index(d["minimum"], lo)
    # Earliest-finish greedy is exact for maximum count of disjoint intervals.
    end = lo
    neg_runs = disjoint = negative = 0
    above = below = 0
    for j in range(lo, len(values)):
        curr = values[j]
        if curr < 0:
            negative += 1
            neg_runs += int(j == lo or values[j - 1] >= 0)
            if j >= end:
                disjoint += 1
                end = j + SIZE
        above += int(curr > control[j])
        below += int(curr < control[j])
    return dict(
        **d,
        negative=negative,
        disjoint=disjoint,
        runs=neg_runs,
        zero=values[lo:].count(0),
        worst_start=DAYS[least],
        worst_end=DAYS[least + SIZE - 1],
        better=above,
        worse=below,
    )


def evaluate(check=False):
    t = build()
    refs = read(PREVIOUS)
    shock = read(SHOCKS)
    pace = src.Pacer()
    results = {}
    records = []
    for n in POOL:
        values = defaultdict(list)
        ledgers = {c: [] for c in BOTH}
        counts = []
        for i in range(COUNT):
            scenario, a, b, num = window(t, n, i)
            for c, v in scenario.items():
                values[c].append(v)
            ledgers["base"].append(a)
            ledgers["stress"].append(b)
            counts.append(num)
            if i % 30 == 0:
                pace.pace()
        if n in (PRIMARY, ANCHOR, "pp.trend", "old5.one"):
            for c in SHARE:
                require(values[c] == shock[n]["values"][c], "CONTROL_STRESS")
            for c in BOTH:
                require(ledgers[c] == refs[n][c]["paths"], "CONTROL_FRESH")
        control = results[PRIMARY]["values"] if n != PRIMARY else values
        periods = {}
        for y in STARTS:
            lo = FIRST[y]
            comparison = {k: summarize(values[k], lo, control[k]) for k in CASES}
            periods[str(y)] = comparison
            for k, z in comparison.items():
                records.append(dict(account=n, year=y, scenario=k, **z))
        results[n] = dict(ledgers=ledgers, values=values, counts=counts, periods=periods)
        print("All starts", n, "losses", *[periods["2021"][k]["negative"] for k in ("stress", *DELAYS)], flush=True)
    publish(OUT, results, check)
    publish(HERE / "windows.csv", content(records), check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
