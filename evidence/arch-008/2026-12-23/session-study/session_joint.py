"""Descriptive max statistic. Reuse the same circular blocks in all columns of a calendar family."""

from __future__ import annotations

import argparse
import numpy as np
from session_source import STUDY, PRODUCTS, prior, read, require, publish
from session_labels import TYPES, money
from session_confirmation import table

PLAN = read(STUDY / "joint-plan.json")


def blocks(data, width):
    n, k = data.shape
    require(0 < width < n and k > 0, "BLOCK_WIDTH")
    m, left = divmod(n, width)
    prefix = np.concatenate((np.zeros((1, k), dtype=np.int64), np.cumsum(np.concatenate((data, data[:width])), axis=0)))
    return prefix[width : width + n] - prefix[:n], prefix[left : left + n] - prefix[:n], m


def dispersion(full, tail, m):
    return np.sqrt(full.var(axis=0) * m + tail.var(axis=0))


def evaluate(data, width, seeds, draws):
    require(draws >= 1000 and data.dtype == np.int64, "INTEGER_SERIES")
    full, tail, m = blocks(data, width)
    sd = dispersion(full, tail, m)
    sums = data.sum(axis=0)
    has = sd > 0
    denom = np.where(has, sd, 1.0)
    original = sums / denom
    n, k = data.shape
    individual = np.zeros(k, dtype=np.int64)
    max_hits = np.zeros(k, dtype=np.int64)
    generator = np.random.default_rng(np.random.SeedSequence(seeds))
    maxima = []
    for start in range(0, draws, 48):
        count = min(48, draws - start)
        idx = generator.integers(n, size=(count, m + 1))
        delta = full[idx[:, :-1]].sum(axis=1) + tail[idx[:, -1]] - sums
        scores = delta / denom
        scores[:, ~has] = -np.inf
        highest = scores.max(axis=1)
        maxima.extend(highest)
        individual += (delta >= sums).sum(axis=0)
        max_hits += (highest[:, None] >= original[None, :]).sum(axis=0)
    threshold = sorted(maxima)[prior.ceil(draws * 975, 1000) - 1] if np.any(has) else None
    out = []
    for i in range(k):
        good = bool(has[i])
        if good:
            require(int(max_hits[i]) >= int(individual[i]), "MAX_TAIL")
        out.append(
            dict(
                sd=round(float(sd[i]), 6),
                score=round(float(original[i]), 7) if good else None,
                threshold=round(float(threshold), 7) if threshold is not None else None,
                individual=round((int(individual[i]) + 1) / (draws + 1), 8) if good else 1,
                max_p=round((int(max_hits[i]) + 1) / (draws + 1), 8) if good else 1,
            )
        )
    return out


def load(kind):
    days = [d for d in prior.dates()[0] if d[:4] >= ("2021" if kind == "fixed" else "2023")]
    heads = []
    columns = []
    for p in PRODUCTS:
        product = read(STUDY / "products" / (p + "-result.json"))
        for item in sorted(product["offers"], key=lambda o: o["key"]):
            if item["kind"] != kind:
                continue
            offset = days.index(item["first"])
            valid_dates = product["dates"][product["dates"].index(item["first"]) :]
            require(
                offset == 5 * int(kind == "fixed" and p == "DCE.lh") and days[offset:] == valid_dates, "CLOCK_ALIGNMENT"
            )
            col = np.zeros(len(days), dtype=np.int64)
            for i, n in item["path"]:
                col[i + offset] = n
            b = item["base"]
            require(int(col.sum()) == b["net"], "TOTAL")
            heads.append(
                [product["name"], p, TYPES[kind], item["key"], item["name"], len(days), b["trades"], money(b["net"])]
            )
            columns.append(col)
    require(len(columns) == (100 if kind == "fixed" else 50), "FAMILY_COUNT")
    return heads, np.stack(columns, axis=1)


def run(check=False):
    rows = []
    output = {}
    for family, kind in enumerate(("fixed", "ridge")):
        heads, data = load(kind)
        batches = [evaluate(data, w, [*PLAN["seeds"], family, w], PLAN["draws"]) for w in PLAN["widths"]]
        entries = {}
        for h, one, two in zip(heads, *batches, strict=True):
            combined = min(1, 2 * max(one["max_p"], two["max_p"]))
            entries[h[1] + "/" + h[3]] = dict(p=combined, blocks=[one, two])
            rows.append(
                [
                    *h,
                    *[result[key] for result in (one, two) for key in ("score", "individual", "max_p")],
                    combined,
                    int(combined <= 0.05),
                ]
            )
        output[kind] = entries
        print(
            kind,
            "active",
            sum(x["blocks"][0]["score"] is not None for x in entries.values()),
            "both",
            sum(x["p"] <= 0.05 for x in entries.values()),
        )
    table(
        "joint",
        "品种 代码 实验 规则 名称 对齐日期数 笔数 净额元 10日标准分 10日单项p 10日同组p 20日标准分 20日单项p 20日同组p 两组最保守p 低于或等于5%",
        rows,
        check,
    )
    publish(STUDY / "joint.json", output, check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
