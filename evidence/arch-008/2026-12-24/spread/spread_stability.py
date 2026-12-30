"""Independent day-by-day posting, admission counterfactuals and overlapping 252-day losses."""

from __future__ import annotations

import argparse
from collections import Counter, deque
import csv
from dataclasses import dataclass
from io import StringIO
from itertools import accumulate

from spread_source import HERE, DAYS, PRODUCTS, TIERS, START, NAMES, read, publish, require, src
from spread_account import WALK, identity
from spread_labels import amount, percent, CASELABEL, EXIT
from spread_collect import assemble
from spread_eval import OUTPUT
from spread_signals import KEYS

CHECKS = tuple(read(HERE / "stability.json")["cases"])
RESULT = HERE / "stability.json.gz"
require(CHECKS == ("base", "stress"), "POSTING_SCOPE")


def days252(days, deltas):
    require(252 <= len(days) == len(deltas), "MATURE_PERIOD")
    cumulative = list(accumulate(deltas, initial=0))
    values = [v - cumulative[j] for j, v in enumerate(cumulative[252:])]
    worst = values.index(min(values))
    quarterly = Counter()
    annual = Counter()
    for day, value in zip(days, deltas, strict=True):
        quarterly[day[:4], (int(day[5:7]) - 1) // 3] += value
        annual[day[:4]] += value
    return dict(
        count=len(values),
        positive=sum(n > 0 for n in values),
        weakest=values[worst],
        start=days[worst],
        end=days[worst + 251],
        exq=sum(deltas) - max(0, max(quarterly.values())),
        exyear=sum(deltas) - max(0, max(annual.values())),
    )


def unit(value, case):
    """Independent fee calculation. No use of a pre-priced order or cached equity."""
    path = value["paths"]["base"]
    gross = [sum(v) for v in path["marks"]]
    stressed = case == "stress"
    for a, b, c, d, x, y, k in path["costs"]:
        gross[0] -= k * c + 2 * x if stressed else a + x
        gross[-1] -= k * d + 2 * y if stressed else b + y
    return gross


@dataclass
class Journal:
    cash: list
    decisions: dict
    trades: dict
    over: list


def post(archive, p, row, case, chosen):
    """Post only today's mark. A position closed today continues to reserve the day's slot."""
    queue = deque()
    active = None
    equity = START
    key, tier = row["key"], row["tier"]
    state = Journal([], {}, {}, [])
    ledger = []
    counts = Counter()
    trades_by_year = Counter()
    running_max = equity
    drawdown = 0
    failed = False
    k = key
    offset = row["offset"]
    for i in range(offset, len(archive)):
        item = archive[i]
        day = item["day"]
        if key == WALK:
            selection = chosen[day[:4]]["pick"]
            if selection:
                k, raw = selection.split("-")
                tier = int(raw)
            else:
                k = None
        event = item["markets"].get(p, {}).get("signals", {}).get(k)
        if event and not failed:
            if queue:
                decision = "持仓占用"
            else:
                # Tier labels map to the planned basis points, with independent absolute and daily limits.
                basis_points = {1000: 10, 1500: 15, 2000: 20, 3000: 30, 5000: 50, 10000: 100}[tier]
                cap = max(0, min(tier * 100, equity * basis_points // 10000, 1000000, equity // 100))
                if event["risk"] > cap:
                    decision = "预算拦截"
                elif event["reserve"] > equity:
                    decision = "资金不足"
                else:
                    raw = event["paths"]["base"]
                    if isinstance(raw, str):
                        decision = {"band": "超价带", "empty": "无共同开盘", "unresolved": "未定价"}[raw]
                        failed = raw == "unresolved"
                    else:
                        decision = "成交"
                        queue.extend(unit(event, case))
                        active = (i, day, k, event, cap, equity)
                        trades_by_year[day[:4]] += 1
            state.decisions[day] = decision
            counts[decision] += 1
        delta = queue.popleft() if queue else 0
        state.cash.append(delta)
        equity += delta
        running_max = max(running_max, equity)
        drawdown = max(drawdown, running_max - equity)
        if active and not queue:
            j, start, name, trade, limit, before = active
            path = trade["paths"]["base"]
            require(path["through"] == day and day[:4] == start[:4], "DAILY_MATURITY")
            pnl = equity - before
            state.trades[start] = pnl
            if -pnl > limit:
                state.over.append([start, name, day, limit, trade["risk"], pnl, EXIT[path["reason"]], path["gap"]])
            ledger.append([name, j - offset, i - offset, before, limit, pnl])
            active = None
    require(active is None and not queue, "UNPOSTED")
    m = row["metrics"][case]
    require(equity - START == m["net"] and m["dd"] == drawdown, "POSTED_CASH")
    require(
        len(state.trades) == m["trades"] and len(state.over) == m["breach"] and bool(failed) == m["incomplete"],
        "POSTED_RISK",
    )
    require(sum(counts.values()) == m["signals"] and counts["持仓占用"] == m["held"], "POSTED_OPPORTUNITIES")
    require(trades_by_year == Counter(m["counts"]), "POSTED_DATES")
    if case == "base":
        require(ledger == [v[:6] for v in row["ledger"]], "POSTED_LEDGER")
        require([[j + offset, v] for j, v in enumerate(state.cash) if v] == row["daily"], "POSTED_MARKS")
    return state


def drivers(low, high, match):
    rows = []
    for day in sorted(low.trades.keys() ^ high.trades.keys()):
        here = day in high.trades
        reason = (low if here else high).decisions.get(day, "后续停止")
        effect = high.trades.get(day, 0) - low.trades.get(day, 0)
        rows.append((day, "新增" if here else "挤掉", reason, effect))
    require(
        len(rows) == match["added"] + match["displaced"] and sum(r[3] for r in rows) == match["delta"], "ENTRY_EFFECTS"
    )
    return rows


def file_buffer(cols):
    text = StringIO()
    w = csv.writer(text, lineterminator="\n")
    w.writerow(cols.split())
    return text, w


def compute(archive, products, pace):
    prefix = "品种 代码 规则 预算 情景 "
    t, s = file_buffer(
        prefix + "滚动窗口数 正净额窗口数 比例% 最差252日净额元 起始日 结束日 去最大盈利季元 去最大盈利年元"
    )
    b, u = file_buffer(prefix + "开仓交易日 实际规则 平仓交易日 单笔限额元 事前风险元 净额元 超额亏损元 退出原因 跳空")
    f, e = file_buffer(prefix + "信号日 变化 另一档当日未成交原因 对净变化贡献元")
    results = {}
    summary = Counter()
    for p in PRODUCTS:
        tapes = {}
        product = products[p]
        results[p] = {}
        for tag in [identity(k, v) for k in KEYS for v in TIERS] + [WALK]:
            row = product["scores"][tag]
            label = [NAMES[p], p, row["key"], percent(row["tier"])]
            results[p][tag] = {}
            for case in CHECKS:
                head = [*label, CASELABEL[case]]
                z = post(archive, p, row, case, product["choices"])
                summary["accounts"] += 1
                summary["days"] += len(z.cash)
                summary["trades"] += len(z.trades)
                begin = 0 if tag == WALK else 62 + 5 * (p == "DCE.lh")
                require(not any(z.cash[:begin]), "WARMUP_CASH")
                value = days252(DAYS[row["offset"] + begin :], z.cash[begin:])
                results[p][tag][case] = value
                s.writerow(
                    [
                        *head,
                        value["count"],
                        value["positive"],
                        round(100 * value["positive"] / value["count"], 4),
                        amount(value["weakest"]),
                        value["start"],
                        value["end"],
                        amount(value["exq"]),
                        amount(value["exyear"]),
                    ]
                )
                for start, k, last, cap, risk, pnl, why, gap in z.over:
                    u.writerow(
                        [*head, start, k, last, amount(cap), amount(risk), amount(pnl), amount(-pnl - cap), why, gap]
                    )
                    summary["breaches"] += 1
                if row["tier"] == TIERS[0]:
                    tapes[row["key"], case] = z
                elif tag != WALK:
                    diffs = drivers(tapes[row["key"], case], z, row["match"][case])
                    for d, change, why, net in diffs:
                        e.writerow([*head, d, change, why, amount(net)])
                        summary["changes"] += 1
            if pace:
                pace.pace()
    return dict(results=results, counts=summary), {"windows": t, "breaches": b, "changes": f}


def run(check=False):
    output, csvs = compute(assemble(True), read(OUTPUT)["products"], src.Pacer())
    publish(RESULT, output, check)
    for k, v in csvs.items():
        publish(HERE / (k + ".csv"), v.getvalue().encode("utf-8-sig"), check)
    print(output["counts"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
