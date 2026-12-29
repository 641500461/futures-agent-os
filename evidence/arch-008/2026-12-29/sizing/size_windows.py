"""Post-selection diagnostic. Check all possible one-year restarts and count only completed round trips."""

from __future__ import annotations

import argparse
from size_rules import DAYS, HERE, BOTH, CU, build, read, publish, require, src, ss
from size_book import operate
from size_challenge import OUTPUT, describe
from size_guard import WINDOW
from protect_labels import content

SIZE = 252
COUNT = len(DAYS) - SIZE + 1
BOOKS = ("old5.one", "base.dynamic", "flow.dynamic", "end.dynamic", "end.two", "end.three")
OUT = HERE / "full-windows.json.gz"


def window(x, name, case, start):
    hi = start + SIZE
    b = operate(x, name, case, span=(start, hi), audit=False)
    amount = fee_buffer = held = 0
    for t in b.orders:
        if t.end < SIZE:
            amount += t.priced.net
            continue
        held += 1
        # Only use the last in-window mark, known tick grid and observed opening charge.
        # Approximate a closing charge on each open contract without claiming a fill.
        amount += sum(v for (v,) in t.leg.marks[: SIZE - t.begin]) - t.priced.slip_in - t.priced.fee_in
        p = t.signal.p
        grid = ss.grid(p, DAYS[hi - 1]) * ss.costs(p)[0].mult
        fee_buffer += t.priced.fee_in * (2 if p == CU else 1)
        fee_buffer += (t.quantity * (2 if case == "stress" else 1) + t.quantity - 1) * grid
    require(amount == sum(b.net) and len(b.net) == SIZE, "MARK")
    return [start, amount, amount - fee_buffer, len(b.orders) - held, held]


def report(rows):
    require(len(rows) == COUNT, "ALL_STARTS")
    net = describe([z for i, v, z, k, h in rows])
    worst = min(rows, key=lambda a: a[2])
    return dict(
        cash=net,
        closed=describe([k for i, v, z, k, h in rows]),
        worst_start=DAYS[worst[0]],
        worst_end=DAYS[worst[0] + SIZE - 1],
        positive_mark=sum(r[1] > 0 for r in rows),
        near=sum(45 <= r[3] <= 55 for r in rows),
        at_least=sum(r[3] >= 50 for r in rows),
        both_near=sum(45 <= r[3] <= 55 and r[2] > 0 for r in rows),
        both_above=sum(r[3] >= 50 and r[2] > 0 for r in rows),
        paths=rows,
    )


def run(check=False):
    x = build()
    prior = {**read(OUTPUT), **read(WINDOW)}
    out = {}
    frame = []
    pace = src.Pacer()
    for n in BOOKS:
        out[n] = {}
        for c in BOTH:
            rows = []
            for i in range(COUNT):
                rows.append(window(x, n, c, i))
                if i % 80 == 0:
                    pace.pace()
            for i, mark, opened, dd, lots, cumulative, held in prior[n][c]["windows"][str(SIZE)]["cases"]:
                require([i, mark, opened - held, held] == [rows[i][j] for j in (0, 1, 3, 4)], "COARSE_CHECK")
            obj = out[n][c] = report(rows)
            cash = obj["cash"]
            frame.append(
                {
                    "账户": n,
                    "成本": c,
                    "空仓起点数": COUNT,
                    "按盯市盈利": obj["positive_mark"],
                    "预留平仓费用后盈利": cash["positive"],
                    "最低净利元": f"{cash['minimum'] / 100:.2f}",
                    "最差开始": obj["worst_start"],
                    "最差结束": obj["worst_end"],
                    "完整开平中位笔数": obj["closed"]["median"],
                    "45至55笔": obj["near"],
                    "至少50笔": obj["at_least"],
                    "盈利且45至55笔": obj["both_near"],
                    "盈利且至少50笔": obj["both_above"],
                }
            )
            print("Retrospective daily restarts", n, c, COUNT, flush=True)
    publish(OUT, out, check)
    publish(HERE / "full-windows.csv", content(frame), check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
