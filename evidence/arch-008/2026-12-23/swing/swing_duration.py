"""Post-screen time diagnostics on the unchanged budget books. Never used by the decision or selection code."""

from collections import Counter
import argparse

from swing_base import HERE, PRODUCTS, NAMES, YEARS, read, publish, require, src
from swing_book import summary
from swing_eval import EVALUATION, paths, names, get_studies
from swing_tape import read_product
from swing_labels import label, SCENARIOS
from swing_export import cash, csvbytes
from structure_book import SOURCE, OUTCOME, RULES, operate

STATES = ("base", "stress", "delay", "combined")


def underwater(deltas):
    """Consecutive exchange dates strictly below the preceding peak. Idle dates count until full recovery."""
    peak = level = span = longest = 0
    begin = end = None
    for i, x in enumerate(deltas):
        level += x
        peak = max(peak, level)
        span = span + 1 if level < peak else 0
        if span > longest:
            longest, begin, end = span, i - span + 1, i
    return longest, begin, end, span


def windows(monthly):
    """Start after the last warm-up month. December 2026 is incomplete. Never drop a quiet month."""
    reference = [f"{year}-{month:02d}" for year in YEARS for month in range(1, 13)]
    sample = reference[reference.index(min(monthly)) :]
    require(sorted(monthly) == sample, "DURATION_CALENDAR")
    included = [m for m in sample if "2021-05" <= m < "2026-12"]
    return [
        (included[i], included[i + 11], sum(monthly[m] for m in included[i : i + 12]))
        for i in range(len(included) - 11)
    ]


def parts(b):
    opened = later = crossed = nights = 0
    changes = [0] * len(b.net)
    previous = -1
    for f in b.orders:
        daily = f.priced.pnl
        require(previous < f.begin <= f.end < len(changes) and len(daily) == f.end - f.begin + 1, "DURATION_OVERLAP")
        require(sum(daily) == f.priced.net, "DURATION_TRADE")
        changes[f.begin : f.end + 1] = daily
        opened += daily[0]
        later += sum(daily[1:])
        crossed += int(f.begin != f.end)
        nights += f.end - f.begin
        previous = f.end
    require(b.net == changes and opened + later == sum(changes), "DURATION_MARKS")
    return len(b.orders), crossed, nights, opened, later


def analyse(p, k, c, b, expected, follow):
    require(summary(b) == expected, "DURATION_ORIGINAL")
    n, count, nights, first, subsequent = parts(b)
    month = Counter()
    for d, x in zip(b.days, b.net, strict=True):
        month[d[:7]] += x
    intervals = windows(month)
    left, right, worst = min(intervals, key=lambda s: s[-1])
    positive = sum(v > 0 for _, _, v in intervals)
    negative = sum(v < 0 for _, _, v in intervals)
    below, i, j, active = underwater(b.net)
    return [
        NAMES[p],
        p,
        "盘中结构" if follow else "主研究",
        RULES[k] if follow else label(k),
        k,
        SCENARIOS[c],
        n,
        count,
        nights,
        cash(first),
        cash(subsequent),
        cash(expected["net"]),
        len(intervals),
        positive,
        negative,
        len(intervals) - positive - negative,
        left,
        right,
        cash(worst),
        below,
        b.days[i] if i is not None else "",
        b.days[j] if j is not None else "",
        active,
    ]


def primary(p, results, frozen):
    records = read_product(p)
    for key in names(p):
        books = paths(p, records, key, "budget", frozen)
        for c in STATES:
            yield analyse(p, key, c, books[c], results[p]["trials"][key]["metrics"][c], False)


def build(check=False):
    frame = [
        [
            "品种",
            "代码",
            "来源",
            "规则",
            "标识",
            "情景",
            "完成笔数",
            "跨日笔数",
            "合计跨交易日数",
            "开仓日净变动元",
            "开仓日以后净变动元",
            "净额元",
            "滚动十二个月区间数",
            "正区间",
            "负区间",
            "平区间",
            "最弱区间开始月",
            "最弱区间结束月",
            "最弱区间净额元",
            "最长低于前高交易日数",
            "低于前高首日",
            "低于前高末日",
            "期末仍低于前高交易日数",
        ]
    ]
    results = read(EVALUATION)["results"]["budget"]
    frozen = get_studies()
    follow = read(OUTCOME)["results"]
    source = read(SOURCE)["years"]
    pace = src.Pacer()
    for p in PRODUCTS:
        frame.extend(primary(p, results, frozen))
        rows = [r for y in YEARS for r in source[str(y)]["receipts"][p]]
        for k in RULES:
            for c in STATES:
                b, _, pair = operate(p, rows, k, c)
                line = analyse(p, k, c, b, follow[p][k]["metrics"][c], True)
                if c == "base":
                    require(
                        line[9:11] == [cash(pair.get(i, 0)) for i in ("first_day", "after_first_day")], "DURATION_PAIR"
                    )
                frame.append(line)
        pace.pace()
    require(len(frame) == 1 + 10 * (16 + 3) * len(STATES), "DURATION_ROWS")
    publish(HERE / "duration.csv", csvbytes(frame), check)
    print("time diagnostics", len(frame) - 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    build(parser.parse_args().check)
