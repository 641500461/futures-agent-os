"""Compact Chinese audit tables. Currency in fen until the CSV boundary."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from io import StringIO

from focus_rules import (
    PRODUCTS,
    HERE,
    YEARS,
    DAYS,
    PP,
    labels,
    market,
    prior,
    read,
    publish,
    require,
    src,
)
from focus_eval import BOTH, CASES, RESULT, OFFSET
from focus_walk import load_until, panel
from focus_placebo import OUTPUT as CONTROLS
from focus_sensitivity import OUTPUT as EXTRA
from spread_account import WALK, operate, metrics, identity
from spread_labels import FAIL, EXIT, CASELABEL, amount, percent, weakest
from swing_book import stamp

FLAGS = {**FAIL, "best_year": "基础或加压去掉最好年份后不盈利"}
CASES_ZH = {**CASELABEL, "legging": "单腿恒等核对"}
COST = {"base": "基础", "stress": "加压"}
K = "品种 代码 账户 规则 单笔预算 最高元"
PERF = "成交 胜率% 盈利因子 毛额元 手续费元 滑点元 薄量扣减元 净额元 累计收益率% 日末回撤元 日末回撤% 最差单笔元 去三笔元 亏损超限"
YEARNAMES = " ".join(f"{y}年净额元" for y in YEARS)
SCHEMA = {
    "summary": K
    + " 信号 占仓拦截 预算拦截 资金拦截 超价带 无量 "
    + PERF
    + " 加压后元 加压去三笔元 去最好一年元 加压去最好一年元 去最好年再去剩余前三笔元 2023起重算元 单项下界元 本轮校正下界元 扩大校正下界元 经济通过 校正通过 完整通过 未通过原因",
    "cases": K + " 情景 " + PERF + " " + YEARNAMES,
    "recent": K
    + " 成本 "
    + PERF
    + " 去最好一年元 去最好年再去剩余前三笔元 "
    + " ".join(f"{y}年净额元" for y in YEARS[2:]),
    "annual": K + " 成本 年份 成交 净额元 上半年元 下半年元",
    "windows": K
    + " 成本 窗口数 正收益窗口数 最低净额元 最差开始 最差结束 去最好季度元 去最好年元 去2026元 空头净额元 多头净额元 去最好年再去剩余前三笔元",
    "blocks": "品种 组合 检验样本 区块交易日数 比较数 次数 非正次数 单项下界元 校正下界元 扩大校正下界元",
    "choices": "品种 代码 年度 截至日期 训练日数 入围 选择 规则 预算 训练得分",
    "triggers": "品种 交易日 交易主力 参考后月 状态 触发项 入场方向 计划风险元 预留含保证金元 撮合条件",
    "rolls": "品种 交易日 旧主力 新主力 旧后月 新后月",
    "trades": K
    + " 成本 信号 合约 方向 入场交易日 进场时间 出场交易日 出场时间 原因 入场权益元 预算元 计划风险元 预留元 峰值保证金元 毛额元 手续费元 滑点元 净额元 出场权益元 超限 跳空",
    "pairs": "品种 起点 选法 风险档 成本 相同成交 新增 移除 新增净额元 移除原净额元 合计差额元 去前三项元 去最好年元 单项下界元 校正下界元 "
    + " ".join(f"{y}年变化元" for y in YEARS),
    "changes": "品种 对照 交易日 方向变动 原因 差额元",
    "fees": K
    + " 成本 原净额元 参考费率净额元 同交易费用影响元 资金变化影响元 总差额元 费用变化笔数 新增成交 移除成交 调整后成交 超限 去三笔元 回撤元",
    "controls": "品种 起点 预设规则 预算 成本 信号数 成交 净额元 全多元 全空元 父规则元 随机方法 次数 低于实测 等于实测 高于实测 至少相当含修正% 第5百分位元 中位元 第95百分位元",
    "calendar": "月份 完整历史月份数 上涨月数 下跌月数 已知方向",
    "seasons": "生猪对照 成本 信号 成交 净额元 去三笔元 日末回撤元 超限 胜率% 盈利因子 "
    + " ".join(f"{y}年净额元" for y in YEARS[2:]),
}
REASONS = {
    "warm": "预热",
    "prelisting": "主力未就绪",
    "roll": "换月",
    "end": "年末或样本末",
    "curve": "后月不足",
    "band": "超价带",
    "empty": "无量",
    "unresolved": "未结清",
    "held": "已占仓",
    "budget": "超预算",
    "capital": "资金不足",
    "trades": "模拟成交",
}
SIDES = {-1: "空", 1: "多", 0: "无"}


def title(p, k):
    return "逐年选择" if k == WALK else labels(p)[k][0]


def money(m, fields):
    return [amount(m[k]) for k in fields.split()]


def performance(m):
    return [
        m["trades"],
        m["winrate"],
        m["factor"],
        *money(m, "gross fee slip penalty net"),
        m["pct"],
        amount(m["dd"]),
        m["dd_pct"],
        *money(m, "worst ex3"),
        m["breach"],
    ]


def selected(group):
    out = {}
    for y, info in group["choices"].items():
        name = info["picked"]
        if name:
            key, raw = name.split("-")
            out[int(y)] = (key, int(raw))
        else:
            out[int(y)] = None
    return out


def replay(x, picks, row, case, recent=False):
    walk = row["key"] == WALK
    policy = picks if walk else {y: (row["key"], row["tier"]) for y in YEARS[2:]}
    args = dict(policy=policy) if walk or recent else dict(key=row["key"], tier=row["tier"])
    journal = []
    acc = operate(x, case, journal=journal, **args)
    ref = row["recent" if recent else "metrics"][case]
    require(all(v == ref[k] for k, v in metrics(acc).items()), "EXPORTED_ACCOUNT")
    return acc, {d: s for d, _, s, _, _ in journal}


class Files:
    def __init__(self):
        self.data = {k: StringIO() for k in SCHEMA}
        self.tables = {k: csv.writer(v, lineterminator="\n") for k, v in self.data.items()}
        self.counts = Counter()
        for k, v in self.tables.items():
            v.writerow(SCHEMA[k].split())

    def put(self, key, *values):
        require(len(values) == len(SCHEMA[key].split()), "BAD_FIELDS_" + key)
        self.tables[key].writerow(values)
        self.counts[key] += 1

    def save(self, check):
        for k, f in self.data.items():
            publish(HERE / f"{k}.csv", f.getvalue().encode("utf-8-sig"), check)
        publish(HERE / "exports.json", self.counts, check)


def inventory(out, history, p):
    last = ""
    count = 0
    for d, r in zip(DAYS, history, strict=True):
        symbol = prior.dates()[1][p].get(d, ("", 0))[0]
        far = market.next_month(p, symbol, d) if p == PP else ""
        if last and last != symbol:
            out.put("rolls", market.NAMES[p], d, last, symbol, market.next_month(p, last, d) if p == PP else "", far)
            count += 1
        last = symbol
        v = r["markets"][p]
        tag = REASONS.get(v, v) if isinstance(v, str) else "可判断"
        keys = "" if isinstance(v, str) else " ".join(v["codes"])
        event = v["event"] if keys else None
        path = event["paths"]["base"] if event else None
        out.put(
            "triggers",
            market.NAMES[p],
            d,
            symbol,
            far,
            tag,
            keys,
            SIDES[event["side"]] if event else "",
            amount(event["risk"]) if event else None,
            amount(event["reserve"]) if event else None,
            REASONS[path] if isinstance(path, str) else "满足价带和成交量" if path else "",
        )
    return count


def boundcols(q):
    return [amount(weakest(q, k)) for k in ("low", "corrected")]


def bounds(out, name, tag, kind, q, number):
    for b in q["blocks"]:
        out.put("blocks", name, tag, kind, b["width"], number, b["draws"], b["below"], *money(b, "low corrected joint"))


def profile(out, p, tag, v):
    name = market.NAMES[p]
    key = v["key"]
    a = v["metrics"]["base"]
    b = v["metrics"]["stress"]
    stages = Counter(a["stages"])
    grade = v["grade"]
    head = [name, p, tag, title(p, key), percent(v["tier"]), v["tier"]]
    out.put(
        "summary",
        *head,
        a["signals"],
        a["held"],
        *[stages[t] for t in ("budget", "capital", "band", "empty")],
        *performance(a),
        *money(b, "net ex3"),
        amount(a["after_year"]),
        amount(b["after_year"]),
        amount(a["after_both"]),
        amount(v["recent"]["base"]["net"]),
        *boundcols(v),
        amount(weakest(v, "joint")),
        *[int(grade[t]) for t in ("economic", "family", "passes")],
        "、".join(FLAGS[f] for f in grade["failed"]),
    )
    for c in CASES:
        q = v["metrics"][c]
        out.put("cases", *head, CASES_ZH[c], *performance(q), *[amount(q["annual"].get(str(y))) for y in YEARS])
    for c in BOTH:
        q = v["metrics"][c]
        m = v["recent"][c]
        out.put(
            "recent",
            *head,
            COST[c],
            *performance(m),
            *money(m, "after_year after_both"),
            *[amount(m["annual"][str(y)]) for y in YEARS[2:]],
        )
        for y in sorted(q["annual"]):
            out.put(
                "annual",
                *head,
                COST[c],
                y,
                q["counts"][y],
                amount(q["annual"][y]),
                amount(q["halves"][y + "H1"]),
                amount(q["halves"][y + "H2"]),
            )
        r = q["rolling"]
        out.put(
            "windows",
            *head,
            COST[c],
            r["count"],
            r["positive"],
            amount(r["weakest"]),
            r["start"],
            r["end"],
            *money(r, "exq exyear"),
            *money(q, "ex2026 short_net long_net after_both"),
        )
    bounds(out, name, tag, "累计净额", v, 129)
    return head


def trades(out, head, c, acc):
    for t in acc.orders:
        z = t.priced
        raw = t.leg
        gross = sum(sum(v) for v in raw.marks)
        out.put(
            "trades",
            *head,
            COST[c],
            t.key,
            t.months[0],
            SIDES[t.side],
            acc.days[t.begin],
            stamp(raw.start),
            acc.days[t.end],
            stamp(raw.end),
            EXIT[raw.reason],
            *[
                amount(v)
                for v in (
                    t.before,
                    t.cap,
                    t.risk,
                    t.reserve,
                    raw.margin,
                    gross,
                    z.fee_in + z.fee_out,
                    z.slip_in + z.slip_out,
                    z.net,
                    t.before + z.net,
                )
            ],
            int(z.net < -t.cap),
            int(raw.gap),
        )


def comparisons(out, group, name, filled, states):
    for tag, q in group["pairs"].items():
        a, b, tier, c = (q[k] for k in ("parent", "child", "tier", "case"))
        out.put(
            "pairs",
            name,
            a,
            b,
            percent(tier),
            COST[c],
            q["kept"],
            len(q["added"]),
            len(q["removed"]),
            *money(q, "contribution foregone delta ex3 after_year"),
            *boundcols(q),
            *[amount(q["annual"][str(y)]) for y in YEARS],
        )
        bounds(out, name, tag, "配对差额", q, 132)
        delta = 0
        for kind, current, opposite, sign, action in (("added", b, a, 1, "新增"), ("removed", a, b, -1, "移除")):
            for i in q[kind]:
                day = DAYS[i]
                status = states[identity(opposite, tier), c].get(day)
                require(status != "trades", "BOTH_ENTERED")
                value = sign * filled[identity(current, tier), c][i]
                out.put(
                    "changes", name, tag, day, action, REASONS[status] if status else "另一规则未触发", amount(value)
                )
                delta += value
        require(delta == q["delta"], "CHANGE_ROLLUP")


def reference(out, p, r):
    for mode, year in (("metrics", 2021), ("recent", 2023)):
        for case, info in r[mode]["scenarios"].items():
            for key, label in (("direction", "同年方向打乱"), ("filter", "同年同向随机筛选")):
                a = info[key]
                out.put(
                    "controls",
                    market.NAMES[p],
                    year,
                    r["anchor"],
                    percent(r["tier"]),
                    COST[case],
                    r[mode]["selected"],
                    info["signal"]["trades"],
                    *[amount(info[q]["net"]) for q in ("signal", "buy", "sell", "parent")],
                    label,
                    a["sample"],
                    a["lower"],
                    a["equal"],
                    a["higher"],
                    round(a["tail"] * 100, 4),
                    *money(a["cash"], "5 50 95"),
                )


def seasonal(out, q):
    for d, s in q["seasons"].items():
        out.put("calendar", d, s["observations"], s["up"], s["down"], SIDES[s["direction"]])
    for k, label in (
        ("all", "所有突破"),
        ("agree", "与往年同向"),
        ("oppose", "与往年反向"),
        ("unclear", "无方向或不足"),
    ):
        for c, r in q["scenarios"][k].items():
            out.put(
                "seasons",
                label,
                COST[c],
                r["signals"],
                r["trades"],
                *money(r, "net ex3 dd"),
                r["breach"],
                r["winrate"],
                r["factor"],
                *[amount(r["annual"][str(y)]) for y in YEARS[2:]],
            )


def make(history, results, ref, extra, pace=None):
    out = Files()
    seasonal(out, extra["calendar"])
    for p in PRODUCTS:
        name = market.NAMES[p]
        group = results[p]
        x = panel(history, p)
        inventory(out, history, p)
        reference(out, p, ref[p])
        choices = selected(group)
        for y, pick in choices.items():
            v = group["choices"][str(y)]
            out.put(
                "choices",
                name,
                p,
                y,
                v["through"],
                v["training_days"],
                len(v["ranking"]),
                v["picked"] or "空仓",
                title(p, pick[0]) if pick else "",
                percent(pick[1]) if pick else "",
                v["score"],
            )
        filled = {}
        states = {}
        for tag, row in group["accounts"].items():
            head = profile(out, p, tag, row)
            for case in BOTH:
                a = extra["tariffs"][p][tag][case]
                out.put(
                    "fees",
                    *head,
                    COST[case],
                    *money(a, "original altered fixed balance delta"),
                    a["changed"],
                    a["added"],
                    a["removed"],
                    a["trades"],
                    a["breaches"],
                    *money(a, "ex3 dd"),
                )
                book, status = replay(x, choices, row, case)
                offset = OFFSET if tag == WALK else 0
                filled[tag, case] = {t.begin + offset: t.priced.net for t in book.orders}
                states[tag, case] = status
                trades(out, head, case, book)
            if pace:
                pace.pace()
        comparisons(out, group, name, filled, states)
    return out


def run(check=False):
    data = make(load_until(YEARS[-1] + 1), read(RESULT)["products"], read(CONTROLS), read(EXTRA), src.Pacer())
    require(data.counts["rolls"] == 116 and data.counts["summary"] == 129 and data.counts["pairs"] == 132, "TABLES")
    data.save(check)
    print(dict(data.counts))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
