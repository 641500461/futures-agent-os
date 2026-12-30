"""Post-screen simultaneous max-deviation sensitivity. No change to the original performance gates."""

from __future__ import annotations
import argparse
from math import ceil, floor
import numpy as np
from balance_rules import STARTS, BOTH, HERE, SPECS, TESTS, FAMILY, read, publish, src, require
from balance_eval import CASH, RESULT, OLD_SINGLE, OLD_SHARED
from protect_book import SPECS as BASE, panel, operate, summary
from protect_cross import SCOPE, CONTROL
from protect_labels import amount as money, content, CASES
from spread_statistics import SEED

OUTPUT = HERE / "dependence.json.gz"


def prior_series(x, year, pace):
    histories = {}
    old = read(OLD_SINGLE)["accounts"]
    secondary = read(OLD_SHARED)["accounts"]
    key = "metrics" if year == 2021 else "recent"
    for p, n in BASE:
        for c in BOTH:
            b = operate(x, BASE[p, n], c, first=year)
            require(summary(b, True) == old[p][n][key][c], "BASE_CASH")
            histories["previous", p + "/" + n, c] = b.net
        if pace:
            pace.pace()
    for n, spec in SCOPE.items():
        if n in CONTROL:
            continue
        for c in BOTH:
            b = operate(x, spec, c, first=year)
            require(summary(b, True) == secondary[n][key][c], "SUPPLEMENT_CASH")
            histories["secondary", n, c] = b.net
        if pace:
            pace.pace()
    require(len(histories) == 316, "EARLIER_UNIVERSE")
    return histories


def compress(records):
    cache = {}
    index = {}
    n = len(next(iter(records.values())))
    for key, path in records.items():
        require(len(path) == n, "SAME_LENGTH")
        index[key] = cache.setdefault(tuple(path), len(cache))
    return list(cache), index


def moments(matrix, width):
    """All circular block starts are equally likely. The last truncated piece is sampled independently."""
    n = len(matrix)
    require(0 < width < n, "LENGTH")
    whole, rest = divmod(n, width)
    extended = np.vstack((matrix, matrix[:width]))
    prefix = np.vstack((np.zeros((1, matrix.shape[1]), dtype=np.int64), extended.cumsum(axis=0)))
    blocks = prefix[width : width + n] - prefix[:n]
    ends = prefix[rest : rest + n] - prefix[:n]
    totals = matrix.sum(axis=0)
    require(
        np.array_equal(blocks.sum(axis=0), width * totals) and np.array_equal(ends.sum(axis=0), rest * totals), "CENTER"
    )
    sd = np.sqrt(whole * np.var(blocks, axis=0) + np.var(ends, axis=0))
    return totals, sd, blocks, ends


def estimate(paths, width, draws, pace=None, columns=28, orders=None):
    """Reset the RNG for each batch of columns so every account sees the exact same dates."""
    n = len(paths[0])
    whole = n // width
    maxima = np.full((draws, 2), -np.inf)
    states = []
    for start in range(0, len(paths), columns):
        matrix = np.ascontiguousarray(np.array(paths[start : start + columns], dtype=np.int64).T)
        totals, sd, blocks, ends = moments(matrix, width)
        eligible = sd > 0
        random = np.random.default_rng([*SEED, width])
        stats = np.empty((draws, len(totals)), dtype=np.int64) if orders else None
        for j in range(0, draws, 160):
            count = min(160, draws - j)
            rows = random.integers(n, size=(count, whole + 1))
            values = blocks[rows[:, :-1]].sum(axis=1) + ends[rows[:, -1]]
            if orders:
                stats[j : j + count] = values
            if np.any(eligible):
                centered = (values[:, eligible] - totals[eligible]) / sd[eligible]
                slot = maxima[j : j + count]
                slot[:, 0] = np.maximum(slot[:, 0], centered.max(axis=1))
                slot[:, 1] = np.maximum(slot[:, 1], -centered.min(axis=1))
            if pace and j % 3200 == 0:
                pace.pace()
        for j, v in enumerate(totals):
            item = dict(net=int(v), sd=round(float(sd[j]), 8))
            if orders:
                item["ranks"] = [int(v) for v in np.partition(stats[:, j], orders)[orders]]
            states.append(item)
        if pace:
            pace.pace()
    require(np.isfinite(maxima).all(), "NONCONSTANT_SERIES")
    rank = ceil(draws * 95 / 100) - 1
    critical = [round(float(v), 10) for v in np.partition(maxima, rank, axis=0)[rank]]
    for v in states:
        v["bounds"] = [floor(v["net"] - t * v["sd"]) for t in critical] if v["sd"] else [None, None]
    return dict(width=width, critical=critical, draws=draws, states=states)


def output_tables(report, check):
    rows = []
    for year in STARTS:
        for c in BOTH:
            for n in SPECS:
                for u in report[str(year)]["values"][n][c]:
                    rows.append(
                        {
                            "起点": year,
                            "成本": CASES[c],
                            "账户": n,
                            "区块长度": u["width"],
                            "净额元": money(u["net"]),
                            "重抽总额标准差元": money(u["sd"]),
                            "原514项下界元": money(u["ranks"][1]) if u["net"] > 0 else "",
                            "同步最大正偏差下界元": money(u["bounds"][0]),
                            "同步最大负偏差下界元": money(u["bounds"][1]),
                        }
                    )
    publish(HERE / "dependence.csv", content(rows), check)


def evaluate(check=False):
    pace = src.Pacer()
    original = panel()
    here = read(CASH)
    final = read(RESULT)["accounts"]
    report = {}
    for year in STARTS:
        paths = prior_series(original, year, pace)
        paths.update({("new", n, c): here[str(year)]["daily"][n][c]["net"] for n in SPECS for c in BOTH})
        require(len(paths) == FAMILY, "COUNT_ALL")
        grouped, index = compress(paths)
        print("Joint universe", year, len(paths), len(grouped), flush=True)
        draws = TESTS["draws"]
        order = [ceil(draws / (20 * size)) - 1 for size in (1, FAMILY, TESTS["wider"])]
        values = {n: {c: [] for c in BOTH} for n in SPECS}
        summary_rows = []
        for i, w in enumerate(TESTS["widths"]):
            block = estimate(grouped, w, draws, pace, orders=order)
            lines = block.pop("states")
            summary_rows.append(dict(**block, constant=sum(item["sd"] == 0 for item in lines)))
            for n in SPECS:
                for c in BOTH:
                    t = lines[index["new", n, c]]
                    if t["net"] > 0:
                        a = final[n]["bounds" if year == 2021 else "recent_bounds"][c][i]
                        require(
                            a["width"] == w and t["ranks"] == [a[v] for v in ("low", "corrected", "joint")],
                            "RANK_REPLICATION",
                        )
                    values[n][c].append(dict(**t, width=w))
            print("Simultaneous", year, w, flush=True)
        report[str(year)] = dict(hypotheses=len(paths), unique=len(grouped), calibration=summary_rows, values=values)
    publish(OUTPUT, report, check)
    output_tables(report, check)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    evaluate(arg.parse_args().check)
