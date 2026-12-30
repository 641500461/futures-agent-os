"""Sensitivity of the observed concentration to repeated trades in the same delivery."""

from __future__ import annotations

import argparse
from collections import Counter

from focus_rules import HERE, DAYS, PRODUCTS, YEARS, PP, market, prior, require, read, publish, src
from focus_eval import BOTH, OFFSET, DESIGN, RESULT
from focus_miss import PLAN as MISS_PLAN, OUTPUT as OMIT, window, drop
from focus_walk import panel, load_until
from focus_tables import replay, amount, COST
from spread_stability import file_buffer
from spread_statistics import synchronized
from spread_account import matched

PLAN = read(HERE / "delivery-plan.json")
require(PLAN["task"] == "ARCH-008" and len(PLAN["checks"]) == 5, "ROBUSTNESS")
OUT = HERE / "delivery.json.gz"
NAMES = {
    "one": "单个交割月",
    "three": "前三笔所在合约",
    "joint": "去最好年和剩余前三笔所在合约",
    "contracts": "前三个正贡献合约",
    "residual": "去最好年和剩余前三个正贡献合约",
}


def archive_coverage(history, check):
    buff, w = file_buffer(
        "品种 代码 首日 末日 主力合约数 主力切换 后月合约数 主力交易日 后月交易日 主力5分钟 后月5分钟 "
        "主力无量5分钟 后月无量5分钟 主力15分钟 后月15分钟 可判断日 首个判断日 最后判断日 预热日 其他跳过日"
    )
    complete, legs = prior.dates()
    require(tuple(complete) == DAYS, "CALENDAR")
    for p in PRODUCTS:
        c = read(HERE / "collection.json")["coverage"][p]
        sessions = [(d, legs[p][d][0]) for d in DAYS if d in legs[p] and legs[p][d][0]]
        contracts = {s for _, s in sessions}
        count = sum(a[1] != b[1] for a, b in zip(sessions, sessions[1:]))
        back = {market.next_month(p, s, d) for d, s in sessions} if p == PP else set()
        ready = [r["day"] for r in history if isinstance(r["markets"][p], dict)]
        require(len(ready) == c["ready"] and len(sessions) == c["main_days"] and count + 1 == len(contracts), "MAIN")
        require(c["main_5m"] == c["main_bars"] * 3 and c.get("later_5m", 0) == c.get("later_bars", 0) * 3, "BARS")
        w.writerow(
            [
                market.NAMES[p],
                p,
                sessions[0][0],
                sessions[-1][0],
                len(contracts),
                count,
                len(back),
                len(sessions),
                c.get("later_days", 0),
                c["main_5m"],
                c.get("later_5m", 0),
                c["main_empty_5m"],
                c.get("later_empty_5m", 0),
                c["main_bars"],
                c.get("later_bars", 0),
                len(ready),
                ready[0],
                ready[-1],
                c["skip_warm"],
                len(sessions) - len(ready) - c["skip_warm"],
            ]
        )
    publish(HERE / "coverage.csv", buff.getvalue().encode("utf-8-sig"), check)


def grouping(original, omit):
    groups = Counter()
    for day, (symbol, value) in original.items():
        if day[:4] != omit:
            groups[symbol] += value
    return sorted([s for s, v in groups.items() if v > 0], key=lambda s: (-groups[s], s))[:3]


def vetoes(days, values, symbols, year=None):
    skip = set(symbols)
    return {d for d, q in zip(days, values, strict=True) if d[:4] == year or (q and q["months"][0] in skip)}


def index(b):
    return {b.days[t.begin]: (t.months[0], t.priced.net) for t in b.orders}


def replacement(left, right, symbols):
    for d in left.keys() & right.keys():
        require(left[d] == right[d], "UNCHANGED_FILL")
    added = right.keys() - left.keys()
    lost = left.keys() - right.keys()
    same = [right[d][1] for d in added if right[d][0] in symbols]
    return dict(
        same=sum(same),
        count=len(same),
        other=sum(right[d][1] for d in added if right[d][0] not in symbols),
        removed=sum(left[d][1] for d in lost),
    )


def time_series(book):
    events = [0] * len(book.days)
    for t in book.orders:
        events[t.end] += t.priced.net
    annual = Counter()
    for d, v in zip(book.days, events, strict=True):
        annual[d[:4]] += v
    require(dict(annual) == book.metric["annual"] and sum(events) == book.metric["net"], "REALIZED_SERIES")
    return events


def analyze(x, base, key, tier, case, miss):
    original = index(base)
    signals = x.tables[key]

    def repeat(kind, symbols, year=None):
        dates = vetoes(x.days, signals, symbols, year)
        alt = drop(x, key, tier, case, dates)
        post = index(alt)
        require(all(day not in dates and day[:4] != year and s not in symbols for day, (s, _) in post.items()), "VETO")
        static = sum(v for d, (_, v) in original.items() if d not in dates)
        diff = matched(base, alt)
        return dict(
            kind=kind,
            symbols=sorted(symbols),
            year=year,
            static=static,
            net=alt.metric["net"],
            trades=alt.metric["trades"],
            breach=alt.metric["breach"],
            dd=alt.metric["dd"],
            annual=alt.metric["annual"],
            extra=diff["added"],
            lost=diff["displaced"],
            suppressed=sum(bool(q) and d in dates for d, q in zip(x.days, signals, strict=True)),
        )

    singles = [repeat("one", [s]) for s in sorted({s for s, _ in original.values()})]
    groups = {}
    for form, peer in (("three", "contracts"), ("joint", "residual")):
        r = miss[form]
        year = r.get("year")
        omitted = {d for d in x.days if d[:4] == year} | set(r["dates"])
        symbols = {original[d][0] for d in r["dates"]}
        record = repeat(form, symbols, year)
        days_only = drop(x, key, tier, case, omitted)
        flow = replacement(original, index(days_only), symbols)
        require(
            days_only.metric["net"] == r["net"] == base.metric["net"] - flow["removed"] + flow["same"] + flow["other"],
            "REPLACEMENT",
        )
        record.update(date_only=r["net"], flow=flow)
        groups[form] = record
        groups[peer] = repeat(peer, grouping(original, year), year)
    return dict(singles=singles, groups=groups)


def study(history, miss, scores, pace=None):
    out = {}
    curves = {"2021": {}, "2023": {}}
    xs = {p: panel(history, p) for p in PRODUCTS}
    for item in miss:
        p, tag, y, case = (item[k] for k in ("p", "tag", "year", "case"))
        require(tag in MISS_PLAN["targets"][p] and case in BOTH and y in curves, "KNOWN_CASE")
        name = f"{tag}-{y}-{case}"
        rec = scores[p]["accounts"][tag]
        base, _ = replay(xs[p], None, rec, case, y == "2023")
        key = rec["key"]
        x = window(xs[p], key, OFFSET if y == "2023" else 0)
        analysis = analyze(x, base, key, rec["tier"], case, item)
        out[name] = dict(p=p, tag=tag, year=y, case=case, net=base.metric["net"], **analysis)
        curves[y][name + "-exit"] = time_series(base)
        curves[y][name + "-daily"] = base.net
        if pace:
            pace.pace()
    require(len(out) == 20, "COVERAGE")
    for y, series in curves.items():
        samples = [
            synchronized(series, w, DESIGN["draws"], DESIGN["family"], DESIGN["wider"], pace=pace)
            for w in DESIGN["widths"]
        ]
        for name, r in out.items():
            if r["year"] != y:
                continue
            r["blocks"] = {method: [q[name + "-" + method] for q in samples] for method in ("daily", "exit")}
            if y == "2021" and r["case"] == "base":
                expected = scores[r["p"]]["accounts"][r["tag"]]["blocks"]
                require(r["blocks"]["daily"] == expected, "PRIMARY_MATCH")
    return out


def export(result, check):
    head = "品种 账户 起始年 成本 原净额元 "
    a, w = file_buffer(
        head + "类型 排除年 排除合约 禁入信号 原成交消失 新增成交 剩余成交 直接扣减后元 "
        "重算净额元 日末回撤元 亏损超限 仅按日期剔除后元 其中同合约替补笔数 同合约替补净额元 其他合约替补净额元 "
        + " ".join(f"{y}元" for y in YEARS)
    )
    b, q = file_buffer(head + "计入日期 分组日数 次数 净额非正次数 单项下界元 按129组下界元 按5000组下界元")
    for v in result.values():
        keys = [market.NAMES[v["p"]], v["tag"], v["year"], COST[v["case"]], amount(v["net"])]
        for r in [*v["singles"], *v["groups"].values()]:
            flow = r.get("flow", {})
            w.writerow(
                [
                    *keys,
                    NAMES[r["kind"]],
                    r["year"],
                    " ".join(r["symbols"]),
                    r["suppressed"],
                    r["lost"],
                    r["extra"],
                    r["trades"],
                    amount(r["static"]),
                    amount(r["net"]),
                    amount(r["dd"]),
                    r["breach"],
                    amount(r.get("date_only")),
                    flow.get("count"),
                    amount(flow.get("same")),
                    amount(flow.get("other")),
                    *[amount(r["annual"].get(str(y))) for y in YEARS],
                ]
            )
        for method, rows in v["blocks"].items():
            for row in rows:
                q.writerow(
                    [
                        *keys,
                        "逐日" if method == "daily" else "退出日",
                        row["width"],
                        row["draws"],
                        row["below"],
                        amount(row["low"]),
                        amount(row["corrected"]),
                        amount(row["joint"]),
                    ]
                )
    for tag, buff in (("deliveries", a), ("whole-trade", b)):
        publish(HERE / (tag + ".csv"), buff.getvalue().encode("utf-8-sig"), check)
    publish(OUT, result, check)


def run(check=False):
    history = load_until(YEARS[-1] + 1)
    archive_coverage(history, check)
    result = study(history, read(OMIT), read(RESULT)["products"], src.Pacer())
    export(result, check)
    print(len(result), "contexts", sum(len(r["singles"]) for r in result.values()), "single delivery exclusions")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
