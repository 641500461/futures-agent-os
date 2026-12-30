"""Count coincident fills and excess losses across the existing independent replays.
These counts are not a portfolio and are never used to increase the sample size for inference.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass

from spread_source import HERE, NAMES, PRODUCTS, read, publish, require, src
from spread_collect import assemble
from spread_eval import OUTPUT
from spread_account import WALK, calendar, operate, metrics
from spread_allocation import PAIRS, policy
from spread_confirmation import TARGET
from spread_confirm_inputs import confirm, inputs
from spread_labels import amount, percent, CASELABEL, EXIT
from spread_stability import file_buffer
from swing_book import stamp
import spread_medium as medium


@dataclass(frozen=True, slots=True)
class Event:
    first: str
    last: str
    legs: tuple
    entry: int
    exit: int
    net: int
    fee: int
    slip: int
    cap: int

    @classmethod
    def create(cls, first, last, symbols, side, begin, end, net, fee, slip, cap):
        require(
            first <= last
            and begin <= end
            and side in (-1, 1)
            and cap > 0
            and len(set(symbols)) == len(symbols) in (1, 2)
            and min(fee, slip) >= 0,
            "ECONOMIC_EVENT",
        )
        legs = tuple(sorted((s, side if idx == 0 else -side) for idx, s in enumerate(symbols)))
        return cls(first, last, legs, begin, end, net, fee, slip, cap)

    def key(self):
        return self.first, self.last, self.legs, self.entry, self.exit, self.net, self.fee, self.slip

    def breach(self):
        return -self.net > self.cap


def summary(entries):
    over = [r for r in entries if r.breach()]
    return (
        len(entries),
        len({r.key() for r in entries}),
        len(over),
        len({r.key() for r in over}),
        len({r.last for r in over}),
        min((r.net for r in over), default=None),
    )


def add(groups, writer, family, p, case, tier, rule, book, baseline, spread):
    rows = groups[p, tier]
    start = len(rows)
    n = 0
    for trade in book.orders:
        leg, paid = trade.leg, trade.priced
        if spread:
            months, op, cl = trade.months, leg.start, leg.end
        else:
            months, op, cl = (trade.month,), leg.start_minute, leg.end_minute
        r = Event.create(
            book.days[trade.begin],
            book.days[trade.end],
            months,
            trade.side,
            op,
            cl,
            paid.net,
            paid.fee_in + paid.fee_out,
            paid.slip_in + paid.slip_out,
            trade.cap,
        )
        rows.append(r)
        if r.breach():
            n += 1
            legs = "/".join(("多" if side > 0 else "空") + code for code, side in r.legs)
            writer.writerow(
                [
                    family,
                    NAMES[p],
                    p,
                    CASELABEL[case],
                    percent(tier),
                    rule,
                    trade.key if spread else trade.rule,
                    r.first,
                    r.last,
                    legs,
                    stamp(r.entry),
                    stamp(r.exit),
                    amount(r.fee),
                    amount(r.slip),
                    amount(trade.risk),
                    amount(r.cap),
                    amount(r.net),
                    amount(-r.net - r.cap),
                    EXIT.get(leg.reason, leg.reason),
                    int(leg.gap),
                ]
            )
    records = rows[start:]
    require(
        n == baseline["breach"]
        and len(records) == baseline["trades"]
        and sum(v.net for v in records) == baseline["net"],
        "EVENT_TIE_OUT",
    )


def compare_markets(primary, extra, writer, pace):
    archive = assemble(True)
    filtered = confirm(archive, inputs())[0]
    for family, tape, alt in (("原规则", archive, False), ("补充条件", filtered, True)):
        for case in PAIRS:
            groups = defaultdict(list)
            for p in PRODUCTS:
                panel = calendar(tape, p)
                actions = policy(extra["decisions"][p] if alt else primary[p]["choices"])
                for tag, r in primary[p]["scores"].items():
                    reference = extra["accounts"][p + "/" + tag]["values"] if alt else r["metrics"]
                    book = (
                        operate(panel, case, policy=actions)
                        if tag == WALK
                        else operate(panel, case, r["key"], r["tier"])
                    )
                    require(metrics(book) == reference[case], "MATCHED_EVENT_PATH")
                    add(groups, writer, family, p, case, r["tier"], tag, book, reference[case], True)
                pace.pace()
            yield family, case, groups


def compare_medium(writer, pace):
    data = medium.load()
    ref = read(medium.OUTPUT)["accounts"]
    for stop, family in (("wide", "上轮日波幅"), ("hour", "上轮前一小时")):
        for case in PAIRS:
            groups = defaultdict(list)
            for p in PRODUCTS:
                for idea in medium.IDEAS:
                    times = medium.timeline(data, p, idea)
                    for tier in medium.TIERS:
                        tag = f"{p}/{idea}/{stop}/{tier}"
                        b = medium.replay(times, p, idea, stop, tier, case)
                        require(b.metric == ref[tag]["metrics"][case], "ORIGINAL_MEDIUM")
                        add(groups, writer, family, p, case, tier, idea, b.account, b.metric, False)
                pace.pace()
            yield family, case, groups


def changes(old, new):
    left = {v.key(): v for v in old}
    right = {v.key(): v for v in new}
    return (
        sorted(left.keys() & right.keys()),
        [right[k] for k in sorted(right.keys() - left.keys())],
        [left[k] for k in sorted(left.keys() - right.keys())],
    )


def shift(family, p, case, tier, old, new, writer, detail):
    kept, added, lost = changes(old, new)
    label = [family, NAMES.get(p, "十品种"), p, CASELABEL[case], percent(tier)]
    writer.writerow(
        [
            *label,
            len(old),
            len(new),
            len(kept) + len(lost),
            len(kept) + len(added),
            len(kept),
            len(added),
            len(lost),
            len(added) - len(lost),
        ]
    )
    if tier != 1500 or case != "base" or p == "all":
        return
    for action, items in (("新增", added), ("移除", lost)):
        for item in items:
            legs = "/".join(("多" if side > 0 else "空") + code for code, side in item.legs)
            detail.writerow(
                [
                    *label,
                    action,
                    item.first,
                    item.last,
                    legs,
                    stamp(item.entry),
                    stamp(item.exit),
                    amount(item.fee),
                    amount(item.slip),
                    amount(item.net),
                ]
            )


def run(check=False):
    switches, delta = file_buffer(
        "范围 品种 代码 情景 对照档 基准记录 对照记录 基准去重 对照去重 共同保留 新增 移除 净增"
    )
    individual, more = file_buffer(
        "范围 品种 代码 情景 对照档 变化 开仓日 平仓日 仓位 开仓时刻 平仓时刻 手续费元 滑点元 净额元"
    )
    over, w = file_buffer(
        "范围 品种 代码 情景 预算 账户 规则 开仓日 平仓日 仓位 开仓时刻 平仓时刻 手续费元 滑点元 计划风险元 限额元 净额元 超额元 原因 跳空"
    )
    table, t = file_buffer("范围 品种 代码 情景 预算 成交记录 不同成交 超限记录 不同超限成交 涉及平仓日 最差超限净额元")
    pace = src.Pacer()
    primary = read(OUTPUT)["products"]
    extra = read(TARGET)
    treated = 0
    for batch in (compare_markets(primary, extra, w, pace), compare_medium(w, pace)):
        for family, case, groups in batch:
            levels = [*medium.TIERS] + ([None] if (PRODUCTS[0], None) in groups else [])
            require(len(groups) == len(PRODUCTS) * len(levels), "EVENT_MATRIX")
            for p in [*PRODUCTS, "all"]:
                baseline = None
                for tier in [*levels, "all"]:
                    entries = [
                        v
                        for (a, k), r in groups.items()
                        if (a == p or p == "all") and (k == tier or tier == "all")
                        for v in r
                    ]
                    if tier == 1000:
                        baseline = entries
                    elif tier in medium.TIERS:
                        shift(family, p, case, tier, baseline, entries, delta, more)
                    nums = summary(entries)
                    t.writerow(
                        [
                            family,
                            NAMES.get(p, "十品种"),
                            p,
                            CASELABEL[case],
                            percent(tier) if tier != "all" else "全部",
                            *nums[:-1],
                            amount(nums[-1]),
                        ]
                    )
                    treated += 1
    require(treated == 660, "EVENT_TABLE")
    for name, f in [
        ("overlap", table),
        ("overlap-loss", over),
        ("overlap-shifts", switches),
        ("overlap-events", individual),
    ]:
        publish(HERE / (name + ".csv"), f.getvalue().encode("utf-8-sig"), check)
    print(treated, "overlap summaries")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
