"""Retrospective shocks, kept out of the prespecified performance gates."""

from __future__ import annotations

import argparse
from quality_rules import HERE, PREV, REFERENCE, STARTS, DAYS, CU, HOG, FIRST, ss, build, publish, read, require, src
from quality_book import operate
from quality_challenge import describe, MIXED
from quality_windows import SIZE, COUNT, OUT as BASE
from protect_labels import content

PLAN = read(HERE / "stress.json")
NAMES = tuple(PLAN["names"])
SHOCKS = tuple(PLAN["scenarios"])
OUT = HERE / "stress-windows.json.gz"
LABELS = {
    "stress": "加压基准",
    "impact": "新增手数额外冲击翻倍",
    "partial": "只成交第一手",
    "plus5_stress": "加压并晚5分钟",
    "plus10_stress": "加压并晚10分钟",
    "combined": "加压并晚15分钟",
    "extra_tick_fixed": "固定所有成交后每手每边再加一跳",
    "without_hog": "移除生猪重排",
    "loss_of_best": "错过窗口内盈利最大的一笔并重排",
}
require(tuple(LABELS) == SHOCKS and NAMES[0] == REFERENCE, "DESIGN")


def marked(b, last, impact=1, more=0):
    """Reserve an indicative exit for open trades. Never borrow exit facts or future marks."""
    after = sum(b.net)
    for t in b.orders:
        p = t.signal.p
        n = t.quantity
        if t.end >= SIZE:
            tick = ss.grid(p, last) * ss.costs(p)[0].mult
            after -= t.priced.fee_in * (2 if p == CU else 1) + (2 * n + (n - 1) * impact) * tick
        else:
            tick = t.leg.costs[0][5]
        after -= more * n * (t.signal.tick + tick)
    return after


def fresh(x, name, i, prior):
    hi = i + SIZE
    end = DAYS[hi - 1]
    span = (i, hi)
    main = operate(x, name, "stress", span=span, audit=False)
    first = marked(main, end)
    require(prior[:3] == [i, sum(main.net), first], "RESTART")
    row = {"stress": first}
    for c in ("impact", "partial", "plus5_stress", "plus10_stress", "combined"):
        b = operate(x, name, c, span=span, audit=False)
        row[c] = marked(b, end, impact=2 if c == "impact" else 1)
    row["extra_tick_fixed"] = marked(main, end, more=1)
    reduced = operate(x, name, "stress", span=span, exclude=HOG, audit=False)
    require(all(t.signal.p != HOG for t in reduced.orders), "NO_HOG")
    row["without_hog"] = marked(reduced, end)
    best = max((t for t in main.orders if t.end < SIZE and t.priced.net > 0), key=lambda t: t.priced.net, default=None)
    if best:
        b = operate(x, name, "stress", span=span, omit=best.signal.key, audit=False)
        require(b.flow["miss"] == 1 and all(t.signal.key != best.signal.key for t in b.orders), "OMIT")
        row["loss_of_best"] = marked(b, end)
    else:
        row["loss_of_best"] = first
    require(tuple(row) == SHOCKS and row["extra_tick_fixed"] <= first, "SHOCKS")
    return row, list(best.signal.key) if best else None


def summaries(values, control, lo, case):
    data = values[lo:]
    d = describe(data)
    i = values.index(d["minimum"], lo)
    delta = [a - b for a, b in zip(data, control[lo:], strict=True)]
    return dict(
        **d,
        start=DAYS[i],
        end=DAYS[i + SIZE - 1],
        negative=sum(v < 0 for v in data),
        above=sum(v > 0 for v in delta),
        tied=delta.count(0),
        below=sum(v < 0 for v in delta),
        matched=case != "loss_of_best",
    )


def run(check=False):
    old = read(PREV / "execution.json.gz")
    new = read(MIXED)
    for y in STARTS:
        for n in (REFERENCE, "base.one", "old4.one"):
            key = str(y)
            require([q[:4] for q in new[key][n]["paths"]] == old[key][n]["paths"], "MIXED_BASELINE")
    x = build()
    fixed = read(BASE)
    out = {}
    frame = []
    pace = src.Pacer()
    for n in NAMES:
        values = {k: [] for k in SHOCKS}
        omissions = []
        for i, v in enumerate(fixed[n]["stress"]["paths"]):
            rows, t = fresh(x, n, i, v)
            for k, z in rows.items():
                values[k].append(z)
            omissions.append(t)
            if i % 24 == 0:
                pace.pace()
        require(len(omissions) == COUNT, "DENOMINATOR")
        record = out[n] = {"values": values, "skips": omissions, "results": {}}
        if n.startswith("pp."):
            require(values["partial"] == out[REFERENCE]["values"]["stress"], "PARTIAL_BASE")
        for y in STARTS:
            summary = record["results"][str(y)] = {}
            for k in SHOCKS:
                a = summary[k] = summaries(values[k], out[REFERENCE]["values"][k], FIRST[y], k)
                frame.append(
                    {
                        "账户": n,
                        "最早起点年": y,
                        "情景": LABELS[k],
                        "窗口数": a["n"],
                        "盈利窗口": a["positive"],
                        "亏损窗口": a["negative"],
                        "最差净元": f"{a['minimum'] / 100:.2f}",
                        "最差起点": a["start"],
                        "最差终点": a["end"],
                        "第五百分位元": f"{a['p05'] / 100:.2f}",
                        "中位净元": f"{a['median'] / 100:.2f}",
                        "高于同情景原单仓": a["above"] if a["matched"] else None,
                        "持平": a["tied"] if a["matched"] else None,
                        "较低": a["below"] if a["matched"] else None,
                    }
                )
        print("Extra challenges", n, len(omissions), flush=True)
    publish(OUT, out, check)
    publish(HERE / "stress-windows.csv", content(frame), check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
