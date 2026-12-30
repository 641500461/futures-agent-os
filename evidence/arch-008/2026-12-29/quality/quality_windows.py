"""Daily flat starts. Compare like-for-like calendars, marking open trades net of an exit allowance."""

from __future__ import annotations
import argparse
from quality_rules import DAYS, HERE, BOTH, CU, REFERENCE, PREV, build, read, publish, require, src, ss
from quality_book import operate
from quality_challenge import OUTPUT, describe
from quality_follow import WATCH, OUTPUT as FOLLOW
from protect_labels import content

SIZE = 252
COUNT = len(DAYS) - SIZE + 1
OUT = HERE / "full-windows.json.gz"


def window(x, name, case, start):
    hi = start + SIZE
    b = operate(x, name, case, span=(start, hi), audit=False)
    amount = fee_buffer = held = gain = loss = 0
    for t in b.orders:
        if t.end < SIZE:
            amount += t.priced.net
            gain += max(t.priced.net, 0)
            loss += max(-t.priced.net, 0)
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
    peak = mark = dd = 0
    for v in b.net:
        mark += v
        peak = max(peak, mark)
        dd = max(dd, peak - mark)
    require(mark == amount, "EQUITY")
    return [
        start,
        amount,
        amount - fee_buffer,
        len(b.orders) - held,
        held,
        dd,
        max(dd, peak - mark + fee_buffer),
        gain,
        loss,
    ]


def report(rows):
    require(len(rows) == COUNT and all(r[0] == i for i, r in enumerate(rows)), "ALL_STARTS")
    net = describe([r[2] for r in rows])
    worst = min(rows, key=lambda r: r[2])
    return dict(
        cash=net,
        closed=describe([r[3] for r in rows]),
        dd=describe([r[6] for r in rows]),
        worst_start=DAYS[worst[0]],
        worst_end=DAYS[worst[0] + SIZE - 1],
        positive_mark=sum(r[1] > 0 for r in rows),
        near=sum(45 <= r[3] <= 55 for r in rows),
        at_least=sum(r[3] >= 50 for r in rows),
        both_near=sum(45 <= r[3] <= 55 and r[2] > 0 for r in rows),
        both_above=sum(r[3] >= 50 and r[2] > 0 for r in rows),
        paths=rows,
    )


def matched(left, right):
    require(len(left) == len(right) and len(left) > 0, "PAIRED_STARTS")
    net = []
    dd = []
    pf = joint = no_worse = same = baseline_red = rescued = lost = 0
    for a, b in zip(left, right, strict=True):
        require(a[0] == b[0], "WINDOW")
        net.append(b[2] - a[2])
        dd.append(b[6] - a[6])
        comparable = bool((a[7] or a[8]) and (b[7] or b[8]))
        ratio_ok = comparable and b[7] * a[8] >= a[7] * b[8]
        pf += int(ratio_ok)
        joint += int(b[2] > a[2] and b[6] <= a[6] and ratio_ok)
        no_worse += int(b[2] >= a[2] and b[6] <= a[6] and ratio_ok)
        same += int(b[2] == a[2])
        baseline_red += int(a[2] < 0)
        rescued += int(a[2] < 0 and b[2] >= 0)
        lost += int(a[2] >= 0 and b[2] < 0)
    return dict(
        net=describe(net),
        dd=describe(dd),
        equal=same,
        pf_ok=pf,
        joint=joint,
        no_worse=no_worse,
        baseline_red=baseline_red,
        rescued=rescued,
        lost=lost,
        red=sum(b[2] < 0 for b in right),
    )


def run(check=False):
    x = build()
    prior = {**read(OUTPUT), **read(FOLLOW)}
    former = read(PREV / "full-windows.json.gz")[REFERENCE]
    out = {}
    frame = []
    pace = src.Pacer()
    for n in (REFERENCE, *(k for k in WATCH if k != REFERENCE)):
        out[n] = {}
        for c in BOTH:
            rows = []
            for i in range(COUNT):
                rows.append(window(x, n, c, i))
                if i % 80 == 0:
                    pace.pace()
            for i, mark, opened, dd, lots, cumulative, held in prior[n][c]["windows"][str(SIZE)]["cases"]:
                require([i, mark, opened - held, held, dd] == [rows[i][j] for j in (0, 1, 3, 4, 5)], "COARSE")
            if n == REFERENCE:
                require([a[:5] for a in rows] == former[c]["paths"], "PREVIOUS_DAILY")
            item = out[n][c] = report(rows)
            cash = item["cash"]
            d = item["matched"] = matched(out[REFERENCE][c]["paths"], rows)
            frame.append(
                {
                    "账户": n,
                    "成本": c,
                    "空仓起点数": COUNT,
                    "按盯市盈利": item["positive_mark"],
                    "预留平仓费用后盈利": cash["positive"],
                    "预留后亏损": d["red"],
                    "最低净利元": f"{cash['minimum'] / 100:.2f}",
                    "最差开始": item["worst_start"],
                    "最差结束": item["worst_end"],
                    "完整开平中位笔数": item["closed"]["median"],
                    "至少50笔": item["at_least"],
                    "净利高于原单仓": d["net"]["positive"],
                    "净利持平": d["equal"],
                    "净利较低": COUNT - d["net"]["positive"] - d["equal"],
                    "净利提高且回撤金额和已平仓盈利因子不差": d["joint"],
                    "最大回撤扩大": d["dd"]["positive"],
                    "由亏转平或盈": d["rescued"],
                    "由平或盈转亏": d["lost"],
                    "净利变化中位数元": f"{d['net']['median'] / 100:.2f}",
                }
            )
        print("Daily starts", n, COUNT, flush=True)
    publish(OUT, out, check)
    publish(HERE / "full-windows.csv", content(frame), check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
