"""Pair each directional signal's actual disposition across accounts. No profits assigned to missed orders."""

from __future__ import annotations

from collections import Counter
from typing import NamedTuple
from ledger import caps, clock, reject, replay, shared
from riskbase import NAMES, SLOTS, LABELS, require
from publish import STEPS, GROUPS, raw

FIELDS = [
    "样本",
    "交易日",
    "品种",
    "代码",
    "合约",
    "观察时刻",
    "规则",
    "方向",
    "趋势",
    "波动",
    "通过状态过滤",
    "区间最差风险元",
    "区间最差目标净收益元",
    "保证金预留元",
    "独立终止原因",
    "独立风险上限元",
    "独立成交净额元",
    "共享终止原因",
    "共享风险上限元",
    "共享成交净额元",
]
BLOCK = {"veto", "occupied", "already"}
ATTEMPT = {"band", "no_print", "expired", "gap_before", "filled"}
FINAL = BLOCK | ATTEMPT | {"risk", "funds", "reward"}


class State(NamedTuple):
    reason: str
    limit: int | None
    net: int | None

    def columns(self):
        return STEPS[self.reason], raw(self.limit), raw(self.net)


def trace(book, lookup):
    """Use cash only after the preceding transaction can have closed under the occupancy rule."""
    require(book.case == "base" and not book.broken, "FULL_MAIN_ONLY")
    frame = {}
    deals = iter(book.deals)
    balance = book.start
    stamp = None
    current = None
    attempted = False
    for (p, code), day, reason in book.history:
        tag = (day, p, code)
        if day != stamp:
            require(stamp is None or day > stamp, "TRACE_ORDER")
            stamp = day
            opening = balance
        if reason == "raw":
            require(current is None and tag not in frame, "ONE_SIGNAL")
            current = tag
            attempted = False
        if reason == "submitted":
            require(current == tag and not attempted, "SUBMISSION")
            attempted = True
        if reason not in FINAL:
            continue
        require(current == tag and attempted == (reason in ATTEMPT), "BAD_DISPOSITION")
        current = None
        event = lookup[p][day].events[code]
        side, stable = event.scores[1]
        require(side == event.side != 0 and stable == (reason != "veto"), "RAW_STATE")
        limit = net = None
        if reason not in BLOCK:
            limit = caps(balance, opening, "base")
            first = reject(event.primary.gate, balance, limit)
            require(first == (None if attempted else reason), "INCORRECT_REASON")
        if reason == "filled":
            t = next(deals)
            require(tag == (t.date, t.product, t.code) and t.before == balance and t.cap == limit, "FILL_REFERENCE")
            balance = t.after
            net = t.net
        frame[tag] = State(reason, limit, net)
    require(current is None and next(deals, None) is None and balance == book.cash, "CASH_TRACE")
    require(len(frame) == book.stages["raw"], "RAW_TRACE")
    return frame


def paired(group, table, expected):
    lookup = {p: {day.date: day for day in seq} for p, seq in table.items()}
    all_main = shared(table)
    joint = trace(all_main, lookup)
    individual = {}
    for p, seq in table.items():
        b = replay(seq)
        require(dict(b.stages) == expected["products"][p]["all"]["metrics"]["base"]["stages"], "SINGLE_CAUSES")
        individual.update(trace(b, lookup))
    require(joint.keys() == individual.keys(), "SAME_RAW_OPPORTUNITIES")
    require(dict(all_main.stages) == expected["joint"]["base"]["stages"], "JOINT_CAUSES")
    priority = list(NAMES)
    rows = []
    for day, p, slot in sorted(joint, key=lambda t: (t[0], clock(t[2]), priority.index(t[1]))):
        d = lookup[p][day]
        event = d.events[slot]
        side, stable = event.scores[1]
        plan = event.primary.gate
        key = day, p, slot
        rows.append(
            [
                GROUPS[group],
                day,
                NAMES[p],
                p,
                d.symbol,
                SLOTS[slot],
                LABELS[slot],
                "多" if side == 1 else "空",
                {-1: "下行", 1: "上行", 0: "震荡"}[d.back.trend],
                {-1: "低", 1: "高", 0: "常态"}[d.back.volatility],
                int(stable),
                raw(plan.risk),
                raw(plan.reward),
                raw(plan.margin),
                *individual[key].columns(),
                *joint[key].columns(),
            ]
        )
    require(all(len(x) == len(FIELDS) for x in rows), "TRACE_COLUMNS")
    return rows


def training(products):
    records = []
    order = ("complete", "adequate", "persistent", "positive", "robust")
    total = Counter()
    for p in NAMES:
        lines = products[p]["walk"]["log"]
        counts = Counter()
        for item in lines:
            require(len(item["arms"]) == 3, "TRAIN_SLOTS")
            counts["trained"] += 3
            counts["chosen"] += int(item["choice"] is not None)
            for trial in item["arms"].values():
                require(set(trial["failed"]) <= set(order), "TRAIN_REASON")
                reason = next((k for k in order if k in trial["failed"]), "passed")
                counts[reason] += 1
        require(counts["trained"] == sum(counts[k] for k in (*order, "passed")), "TRAIN_REASONS")
        records.append([NAMES[p], *[counts[k] for k in ("trained", *order, "passed", "chosen")]])
        total.update(counts)
    records.append(["合计", *[total[k] for k in ("trained", *order, "passed", "chosen")]])
    return records
