"""Secondary precision check for the existing circular block resampling law, with no sampling or new gates."""

from __future__ import annotations
import argparse
from collections import Counter
from functools import lru_cache
import numpy as np
from transfer_rules import (
    HERE,
    STARTS,
    WINDOWS,
    TESTS,
    FAMILY,
    CONTRASTS,
    BOTH,
    read,
    require,
    publish,
    src,
    PARENTS,
    with_copper,
)
from transfer_eval import CASH, RESULT, PAIR
from protect_labels import CASES, content

OUTPUT = HERE / "precision.json.gz"

# A numerical allowance, not a formal interval proof for the floating-point FFT.
TOL = 1e-9
LIMIT = 1 << 20
COARSE = 2000
WIDE = TESTS["wider"]


def spans(net, width):
    """All circular start dates, also for the independent truncated last piece."""
    n = len(net)
    require(0 < width <= n, "WIDTH")
    copies, last = divmod(n, width)
    v = np.asarray(net, dtype=np.int64)
    roll = np.r_[0, np.cumsum(np.r_[v, v[:width]])]
    full = roll[width : width + n] - roll[:n]
    tail = roll[last : last + n] - roll[:n]
    require(int(full.sum()) == width * sum(net) and int(tail.sum()) == last * sum(net), "CIRCULAR_SUM")
    return copies, full, tail


def scale(a, step):
    bins = (a + step // 2) // step
    delta = a - bins * step
    base = int(bins.min())
    return bins - base, base, int(delta.min()), int(delta.max())


def interval(terms, step):
    """Price the rounded distribution by linear convolution. Bound the unrounded CDF with worst rounding errors."""
    r, full, tail = terms
    f, f0, lo, hi = scale(full, step)
    t, t0, left, right = scale(tail, step)
    bottom = r * f0 + t0
    size = r * int(f.max()) + int(t.max()) + 1
    if size > LIMIT:
        return None
    length = 1 << (size - 1).bit_length()

    def bins(a):
        return np.fft.rfft(np.bincount(a) / len(a), n=length)

    total = np.fft.irfft(bins(f) ** r * bins(t), n=length)
    require(
        abs(float(total.sum()) - 1) < TOL
        and abs(float(total[total < 0].sum())) < TOL
        and float(np.abs(total[size:]).sum()) < TOL,
        "NUMERIC_MASS",
    )

    def cdf(residual):
        high = (-residual) // step - bottom
        return float(total[: max(0, min(size, high + 1))].sum())

    low = max(0.0, cdf(r * hi + right) - TOL)
    high = min(1.0, cdf(r * lo + left) + TOL)
    require(0 <= low <= high <= 1, "ENVELOPE")
    return dict(
        step=step,
        low=round(low, 13),
        high=round(high, 13),
        bins=size,
        maximum_error=max(abs(r * lo + left), abs(r * hi + right)),
    )


def status(q, count):
    target = 0.05 / count
    return "above" if q["low"] > target else "below" if q["high"] < target else "unclear"


def sparse_interval(terms):
    """For sparse laws, shift each block by its minimum and truncate above the last nonpositive total."""
    r, full, tail = terms
    if max(len(set(full)), len(set(tail))) > 24:
        return None
    barrier = -(r * int(full.min()) + int(tail.min()))
    if not 0 <= barrier <= LIMIT:
        return None
    # Shifted increments are nonnegative so discarded paths never return to the lower tail.
    prev = np.zeros(barrier + 1, dtype=float)
    prev[0] = 1.0
    for values, number in ((full, r), (tail, 1)):
        weights = Counter(int(v) for v in values - values.min() if v <= barrier)
        for _ in range(number):
            curr = np.zeros_like(prev)
            for step, weight in weights.items():
                curr[step:] += prev[: barrier + 1 - step] * (weight / len(values))
            prev = curr
    mass = float(prev.sum())
    return dict(
        step=1, low=round(max(0, mass - TOL), 13), high=round(min(1, mass + TOL), 13), bins=barrier + 1, maximum_error=0
    )


def finest(terms):
    """Smallest conservative grid step fitting the memory cap, allowing for each rounded endpoint."""
    count, full, tail = terms
    span = count * int(np.ptp(full)) + int(np.ptp(tail))
    return span // (LIMIT - count - 3) + 1


@lru_cache(maxsize=256)
def estimate(net, width, family):
    terms = spans(net, width)
    result = None
    for step in (max(COARSE, finest(terms)), finest(terms), None):
        row = interval(terms, step) if step else sparse_interval(terms)
        if not row:
            break
        result = dict(**row, method="fft" if step else "truncated", family=status(row, family), wide=status(row, WIDE))
        if "unclear" not in (result["family"], result["wide"]):
            break
    require(result is not None, "FIRST_ENVELOPE")
    return result


def overall(checks):
    if all(v == "below" for v in checks):
        return "below"
    return "above" if "above" in checks else "unclear"


def evidence(cash, accounts, changes, pace):
    scope = sorted(set(WINDOWS) | {n for n, a in accounts.items() if a["gate"]["cost_and_tail"]})
    matched = {with_copper(n, "CA") + ">" + with_copper(n, "CDn") for n in PARENTS}
    data = {}
    for y in STARTS:
        year = str(y)
        curves = cash[year]["daily"]
        for n in [*scope, *sorted(matched)]:
            pair = n in matched
            size = CONTRASTS if pair else FAMILY
            for c in BOTH:
                if pair:
                    z = changes[year][n]
                    before, after = [curves[z[k]][c]["net"] for k in ("from", "to")]
                    series = tuple(v - u for u, v in zip(before, after, strict=True))
                    sample = z[c]["bounds"]
                else:
                    series = tuple(curves[n][c]["net"])
                    sample = accounts[n]["bounds" if y == 2021 else "recent_bounds"][c]
                tests = []
                for width in TESTS["widths"]:
                    runs = next((t for t in sample if t["width"] == width), None)
                    require((sum(series) > 0) == bool(runs), "DRAWS")
                    tests.append(
                        dict(
                            width=width,
                            simulated_below=runs["below"] if runs else None,
                            **estimate(series, width, size),
                        )
                    )
                    pace.pace()
                data.setdefault(n, {}).setdefault(year, {})[c] = dict(
                    type="contrast" if pair else "book",
                    comparisons=size,
                    terms=tests,
                    family=overall([t["family"] for t in tests]),
                    wide=overall([t["wide"] for t in tests]),
                )
        print("Bootstrap law diagnostics", year, len(scope), len(matched), flush=True)
    return data


def evaluate(check=False):
    accounts = read(RESULT)["accounts"]
    data = evidence(read(CASH), accounts, read(PAIR), src.Pacer())
    rows = []
    tally = Counter()
    caption = {"above": "非正质量高于阈值", "below": "非正质量低于阈值", "unclear": "边界待定"}
    for n, periods in data.items():
        for y, scenarios in periods.items():
            for c, item in scenarios.items():
                tally[(item["type"], item["family"], item["wide"])] += 1
                for t in item["terms"]:
                    rows.append(
                        {
                            "账户或差额": n,
                            "起点": y,
                            "成本": CASES[c],
                            "组内项数": item["comparisons"],
                            "区块交易日": t["width"],
                            "20万次中非正次数": t["simulated_below"],
                            "卷积": "截断逐分" if t["method"] == "truncated" else "分档",
                            "取整步长元": t["step"] / 100,
                            "最多误差元": t["maximum_error"] / 100,
                            "非正质量下沿": format(t["low"], ".13f"),
                            "非正质量上沿": format(t["high"], ".13f"),
                            "本区块组内": caption[t["family"]],
                            "本区块扩大": caption[t["wide"]],
                            "三种区块合计组内": caption[item["family"]],
                            "三种区块合计扩大": caption[item["wide"]],
                        }
                    )
    print("By type and both cutoffs", dict(tally))
    publish(OUTPUT, data, check)
    publish(HERE / "precision.csv", content(rows), check)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    evaluate(p.parse_args().check)
