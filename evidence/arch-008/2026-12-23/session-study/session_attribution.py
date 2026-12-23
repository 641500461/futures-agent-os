"""Explanations over the fixed ledgers only. No search or change to any entry or exit."""

from __future__ import annotations
import argparse
from collections import Counter
from session_source import STUDY, PRODUCTS, NAMES, NAMES_BY_SLOT, require, read, publish
from session_labels import money, TYPES
from session_eval import results
from session_ledger import tape, ALL
from session_confirmation import table


def hurdle(trades, gross, fee, slip):
    if not trades:
        return "无成交"
    if gross <= 0:
        return "毛额未盈利"
    if gross <= fee:
        return "手续费后未盈利"
    if gross <= fee + slip:
        return "滑点后未盈利"
    return "净盈利"


def position_marks(path, i, j, net):
    require(0 <= i <= j < len(path) and sum(path[i : j + 1]) == net, "PATH_BALANCE")
    return path[i], net - path[i]


def decisions(votes):
    active = [q for q in votes if q]
    n = len(set(active))
    return n, len(active) - n, int(n == 2)


def windows(kind, annual):
    cut = "2023" if kind == "fixed" else "2024"
    return sum(v for y, v in annual.items() if y <= cut), sum(v for y, v in annual.items() if y > cut)


def clocks(p, source):
    data = []
    for k, name in enumerate(NAMES_BY_SLOT):
        events = [r[3][k][0] for r in source if r[3][k]]
        count = Counter()
        for pair in events:
            n, same, both = decisions(pair)
            count.update(
                signs=n, repeated=same, opposite=both, active=int(n > 0), total=sum(int(bool(v)) for v in pair)
            )
        require(count["active"] + count["opposite"] == count["signs"] == count["total"] - count["repeated"], "SIGNALS")
        data.append(
            [NAMES[p], p, name, len(events), *[count[k] for k in ("total", "active", "signs", "repeated", "opposite")]]
        )
    return data


def explain(p, offer, ref, overruns):
    m = ref["metrics"]
    a = m["base"]
    kind = offer["kind"]
    key = offer["key"]
    days = [0] * offer["days"]
    for i, n in offer["path"]:
        days[i] = n
    sides = Counter()
    head = [NAMES[p], p, TYPES[kind], key, offer["slot"], offer["style"], offer["name"]]
    for j, r in enumerate(offer["fills"], 1):
        (
            _,
            code,
            side,
            start,
            exit_time,
            exit_day,
            why,
            age,
            cap,
            risk,
            gross,
            fo,
            fc,
            so,
            sc,
            net,
            gap,
            tie,
            thin,
            begin,
            end,
            after,
        ) = r
        first, other = position_marks(days, begin, end, net)
        sides.update(first=first, later=other, excess=max(0, -net - cap), gaps=gap, ties=tie, thin=thin)
        sides[side] += net
        sides["n" + side] += 1
        sides["carried" if age else "today"] += net
        if -net > cap:
            overruns.append(
                [
                    *head,
                    j,
                    code,
                    side,
                    start,
                    exit_time,
                    exit_day,
                    why,
                    age,
                    gap,
                    tie,
                    *[money(n) for n in (risk, cap, net, -net - cap)],
                ]
            )
    require(
        a["net"] == sides["多"] + sides["空"] == sides["first"] + sides["later"] == sides["carried"] + sides["today"]
        and sides["excess"] == a["excess"]
        and sides["n多"] == a["long"],
        "ATTRIBUTION_BALANCE",
    )
    k = hurdle(a["trades"], a["gross"], a["fee"], a["slip"])
    before, after = windows(kind, a["annual"])
    low, high = windows(kind, m["stress"]["annual"])
    year = max(a["annual"], key=a["annual"].get)
    require(
        (k == "净盈利") == bool(a["net"] > 0) and before + after == a["net"] and low + high == m["stress"]["net"],
        "SPLIT",
    )
    values = [
        a["gross"],
        a["gross"] - a["fee"],
        a["net"],
        a["net"] - a["slip"],
        m["stress"]["net"],
        before,
        after,
        low,
        high,
        a["net"] - a["annual"]["2026"],
        a["ex3"],
        m["stress"]["ex3"],
        sides["多"],
        sides["空"],
        sides["today"],
        sides["carried"],
        sides["first"],
        sides["later"],
    ]
    summary = [
        *head,
        a["trades"],
        sides["n多"],
        sides["n空"],
        a["overnight_trades"],
        k,
        *map(money, values),
        year if a["trades"] else "",
        money(a["annual"][year]),
        money(ref["omit_best_year"]),
        money(a["dd"]),
        sides["gaps"],
        sides["ties"],
        sides["thin"],
        a["breach"],
        money(sides["excess"]),
    ]
    fixed = kind == "fixed"
    stat = Counter(
        studies=1,
        trades=a["trades"],
        held_overnight=a["overnight_trades"],
        gross=int(a["gross"] > 0),
        fee=int(a["gross"] - a["fee"] > 0),
        positive=int(a["net"] > 0),
        stress=int(m["stress"]["net"] > 0),
        overrun=a["breach"],
        signal=ref["signals"],
        occupied=ref["blocked_by_position"],
        splits=int(min(before, after) > 0),
        both_stress=int(min(low, high) > 0),
        ex3=int(a["ex3"] > 0),
        stress_ex3=int(m["stress"]["ex3"] > 0),
        without_2026=int(a["net"] > 0 and a["net"] > a["annual"]["2026"]),
        durable=int(a["net"] > 0 and a["ex3"] > 0 and m["stress"]["net"] > 0 and m["combined"]["net"] > 0),
        sample=int(a["trades"] >= (30 if fixed else 20)),
        gaps=sides["gaps"],
        ties=sides["ties"],
    )
    for name in ("budget", "capital", "band", "empty"):
        stat[name] = a["stages"].get(name, 0)
    for name in ("pre", "nominal", "family", "strong"):
        stat[name] = int(ref["test"][name])
    stat[k] = 1
    require(
        stat["signal"] == sum(stat[t] for t in ("occupied", "budget", "capital", "band", "empty", "trades")),
        "ENTRY_COUNTS",
    )
    return summary, stat


def run(check=False):
    outcomes = results()
    counters = {}
    totals = {}
    groups = {}
    slots = []
    summary = []
    overruns = []
    for p in PRODUCTS:
        slots.extend(clocks(p, tape(p)))
        counters[p] = {}
        for offer in read(STUDY / "products" / (p + "-result.json"))["offers"]:
            form = offer["kind"]
            if form == "annual":
                continue
            record = outcomes[p]["records"][offer["key"]]
            detail, stat = explain(p, offer, record, overruns)
            summary.append(detail)
            counters[p].setdefault(form, Counter()).update(stat)
            totals.setdefault(form, Counter()).update(stat)
            typ = ALL[offer["key"]]
            label = f"{form}/{typ.slot}/" + ("day" if typ.flat else "swing")
            groups.setdefault(label, Counter()).update(stat)
    require(
        len(slots) == 30 and len(summary) == 150 and len(overruns) == sum(c["overrun"] for c in totals.values()),
        "ATTRIBUTION_SCOPE",
    )
    require(
        sum(x[4] for x in slots)
        == sum(totals_["signal"] for k, totals_ in groups.items() if k.startswith("fixed/") and k.endswith("swing")),
        "UNIQUE_SIGNALS",
    )
    table("clocks", "品种 代码 决策时段 可判断时点 原始触发次数 有信号时点 去重方向数 两条同向 两条相反", slots, check)
    table(
        "attribution",
        "品种 代码 实验 规则 时段 方式 名称 笔数 多笔数 空笔数 跨日笔数 盈利阶段 毛额元 仅扣手续费元 净额元 固定账本再扣一跳每边元 加压元 前段净额元 后段净额元 前段加压元 后段加压元 至2025年末元 去前三笔元 加压去前三笔元 多头净额元 空头净额元 当日平净额元 跨日交易净额元 开仓日净变化元 剩余持仓日净变化元 最佳年 最佳年元 去最佳年元 日末最大回撤元 跳过止损数 同根双触及数 薄量笔数 超限笔数 超出金额元",
        summary,
        check,
    )
    table(
        "overruns",
        "品种 代码 实验 规则 时段 方式 名称 序号 合约 方向 入场北京时间 退出北京时间 退出交易日 原因 持仓跨日数 跳过止损 同根双触及 风险估计元 预算元 净额元 超出金额元",
        overruns,
        check,
    )
    publish(STUDY / "attribution.json", dict(totals=totals, products=counters, groups=groups), check)
    print("independent counts", len(summary), "clocks", len(slots), "losses over limit", len(overruns))


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    run(a.parse_args().check)
