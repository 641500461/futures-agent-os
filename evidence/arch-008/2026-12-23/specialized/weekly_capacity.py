"""Supplementary single-account views. No data fetch, policy changes or changes to the weekly ledger."""

from __future__ import annotations
from collections import Counter
from types import SimpleNamespace
from io import StringIO
import csv

from cashbook import price
from market_scope import prior, require
from weekly_priority import PP, CORN, FUEL
import retry_watch

PROFILES = (
    ("聚丙烯和玉米", (PP, CORN), False),
    ("三条仅试一次", (PP, CORN, FUEL), False),
    ("三条允许重试", (PP, CORN, FUEL), True),
)
FIELDS = "days signals opened closed retries extra held conflicts blocked missed fee slip net realized breach".split()


def cap_for(name, cash, expanded):
    """Only the PP band in the supplementary pair, never the PP leg of fuel."""
    if expanded and name == PP:
        return max(0, min(150_000, cash * 15 // 10_000, 1_000_000, cash // 100))
    return prior.limit(cash)


def decide(row, names, retry, busy, state, *, expanded=False, events=None):
    hits = []
    for name in names:
        p, k = name.split("/")
        if v := row["events"].get(p, {}).get(k):
            hits.append((name, v))
    state["signals"] += len(hits)
    cash = prior.START + state["net"]

    def record(name, item, status, tested=False):
        if events is not None:
            events.append(
                (
                    row["day"],
                    name,
                    "/".join(item["months"]),
                    item["side"],
                    item["risk"],
                    cash if tested else None,
                    cap_for(name, cash, expanded) if tested else None,
                    status,
                )
            )

    if busy:
        state["held"] += len(hits)
        for name, item in hits:
            record(name, item, "持仓跳过")
        return None
    for idx, (name, item) in enumerate(hits):
        cap = cap_for(name, cash, expanded)
        if item["risk"] > cap or item["reserve"] > cash:
            record(name, item, "超预算" if item["risk"] > cap else "保证金不足", True)
            state["blocked"] += 1
            continue
        state["conflicts"] += len(hits) - idx - 1
        path = item["paths"]["base"]
        again = retry and name == FUEL and isinstance(path, str) and path in ("band", "empty")
        if again:
            state["retries"] += 1
            path = item["paths"]["delay"]
        record(
            name,
            item,
            {"band": "价格越界", "empty": "无量"}.get(path)
            if isinstance(path, str)
            else ("重试成交" if again else "成交"),
            True,
        )
        for other, ignored in hits[idx + 1 :]:
            record(other, ignored, "同日冲突")
        if isinstance(path, str):
            require(path in ("band", "empty"), "SHARED_MATCH")
            state["missed"] += 1
            return None
        state["extra"] += int(again)
        return SimpleNamespace(name=name, months="/".join(item["months"]), cap=cap, leg=SimpleNamespace(**path))
    return None


def run(rows, ends, names, retry, case, *, expanded=False, events=None):
    require(ends == sorted(set(ends)) and case in ("base", "stress"), "SHARED_WEEK")
    s = Counter()
    peak = draw = pos = 0
    state = {}
    trade = None
    for friday in ends:
        while pos < len(rows) and rows[pos]["day"] <= friday:
            proposal = decide(rows[pos], names, retry, trade is not None, s, expanded=expanded, events=events)
            if proposal is not None:
                require(trade is None, "SHARED_OVERLAP")
                trade = proposal
                trade.start = pos
                trade.posted = price(trade.leg, case)
                last = pos + len(trade.posted.pnl) - 1
                require(
                    last < len(rows)
                    and trade.leg.through == rows[last]["day"]
                    and (trade.leg.reason != "open" or last == len(rows) - 1),
                    "SHARED_DATE",
                )
                s.update(opened=1, fee=trade.posted.fee_in, slip=trade.posted.slip_in)
            if trade is not None:
                values = trade.posted
                j = pos - trade.start
                s["net"] += values.pnl[j]
                if j == len(values.pnl) - 1 and trade.leg.reason != "open":
                    s.update(
                        closed=1,
                        realized=values.net,
                        fee=values.fee_out,
                        slip=values.slip_out,
                        breach=int(-values.net > trade.cap),
                    )
                    trade = None
            peak = max(peak, s["net"])
            draw = max(draw, peak - s["net"])
            pos += 1
            s["days"] += 1
        require(s["signals"] == sum(s[k] for k in ("opened", "held", "conflicts", "blocked", "missed")), "SHARED_COUNT")
        require(s["opened"] == s["closed"] + int(trade is not None), "SHARED_POSITION")
        mark = s["net"] - s["realized"]
        require(mark == (sum(trade.posted.pnl[: pos - trade.start]) if trade else 0), "SHARED_MARK")
        state[friday] = {
            **{k: s[k] for k in FIELDS},
            "dd": draw,
            "mark": mark,
            "contract": trade.months if trade else "",
        }
    require(pos == len(rows), "SHARED_PENDING")
    return state


def report(series, ends):
    rows = [r for r in series if r["day"] >= retry_watch.SINCE]
    groups = {
        label: {case: run(rows, ends, names, retry, case) for case in ("base", "stress")}
        for label, names, retry in PROFILES
    }
    buf = StringIO()
    output = csv.writer(buf, lineterminator="\n")
    output.writerow(
        "周五 组合 成本 起始日 本周交易日 本周开仓 本周平仓 本周净变化元 累计开仓 累计平仓 发起重试 重试成交 持仓跳过 同日冲突 资金拦截 未匹配 累计手续费元 累计滑点元 累计已实现元 未平仓浮动元 含浮动净额元 日末最大回撤元 超限笔数 持仓合约".split()
    )
    lines = [
        "### 同一笔资金能否容纳三条策略",
        "",
        f"从 {retry_watch.SINCE} 交易日统一起算。每组独立 100 万元，最多一个持仓或一组价差。按聚丙烯、玉米、燃料油的先后检查，首次通过预算和保证金检查的模拟委托即占用当天机会，平仓当天不再开仓。仅燃料油重试组可在原价带内再试一次。",
        "",
    ]
    if rows:
        lines.extend(
            [
                "| 组合 | 本周净变化 | 累计开仓 / 平仓 | 含浮动净额 | 加压净额 | 日末最大回撤 |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
    else:
        lines.append("三组合尚无同一起点的新交易日。")
    previous = {}
    for end in ends:
        for label, d in groups.items():
            for case, cost in (("base", "基础"), ("stress", "加压")):
                item = d[case][end]
                prior_state = previous.get((label, case), Counter())
                previous[label, case] = item

                def delta(k):
                    return item[k] - prior_state[k]

                def c(n):
                    return f"{n / 100:.2f}" if item["days"] else ""

                output.writerow(
                    [
                        end,
                        label,
                        cost,
                        retry_watch.SINCE,
                        delta("days"),
                        delta("opened"),
                        delta("closed"),
                        c(delta("net")),
                        *[
                            item[k]
                            for k in ("opened", "closed", "retries", "extra", "held", "conflicts", "blocked", "missed")
                        ],
                        *[c(item[k]) for k in ("fee", "slip", "realized", "mark", "net", "dd")],
                        item["breach"],
                        item["contract"],
                    ]
                )
                if rows and end == ends[-1] and case == "base":
                    lines.append(
                        f"| {label} | {c(delta('net'))} | {item['opened']} / {item['closed']} | {c(item['net'])} | {c(d['stress'][end]['net'])} | {c(item['dd'])} |"
                    )
    lines.extend(
        [
            "",
            "[共用资金逐周明细](priority-capacity.csv)包含同日冲突、持仓跳过和未匹配。只使用上述三条规则的既有周记录，各组合分别结算，不能相加。",
            "",
        ]
    )
    return lines, buf.getvalue().encode("utf-8-sig")
