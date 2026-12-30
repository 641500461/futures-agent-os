"""Count independent openings separately from repeated strategy accounts. No cash pooling."""

from __future__ import annotations
from collections import Counter
from statistics import median
import argparse
from medium_source import PRODUCTS, IDEAS, STOPS, WEEK, require
from medium_eval import results, Result, price
from medium_data import load
from medium_contrasts import save
from medium_labels import title, MARKETS, TYPES, EXITS, cny, point

GROUPS = "类型 范围 保护 账户 有成交 成交笔次 跨日笔次 超限笔次 超限独立记录 正毛额 扣手续费后仍正 正净额 加压正 延迟正 去三正 加压去三正 至2025年正 至2025年加压正 至2025年及2026年均正 去最佳年正 经济通过 完整通过"
CLOCKS = "品种 代码 保护 观测周 发信号周 方向冲突周 去重方向数 原始候选 持仓跳过 预算不足 保证金不足 越界 无量 成交笔次 成交开盘数 成交开盘方向数 成交开盘平均重复 最大重复 保护退出 持满上限 换月 期末 实际超限"
NAMES = dict(single="全部单品种", common="共用资金", all="全部正式", annual="逐年选择")
POLICY = "账户 可比较 日判断正 周判断正 日判断加压正 周判断加压正 日判断成交 周判断成交 日成本中位数元 周成本中位数元 节省成本中位数元 毛额差中位数元 净额差中位数元 周净额较高 周净额较低 同额 周加压较高 节省费用但仍亏损 净额从负转正 净额从正转负 可延长笔次 退出K线改变 退出净额改变 同K线异净额 异K线同净额 延长后改善 延长后变差"


DURATION = (
    "编号 交易合约 方向 入场K线 8日退出K线 中期退出K线 8日原因 中期原因 K线变动 净额变动 8日净额元 中期净额元 增量元"
)


def duration_cash(data, key, b):
    px = Counter()
    rows = []
    for t in b["orders"]:
        r = data.rows[t["begin"]][t["p"]]
        old = Result(*r.paths[t["path"][:2] + "fast"])
        earlier = price(t["p"], old, "base").net
        diff = t["net"] - earlier
        timing = t["exit"] != old.end_minute
        if not timing and not diff:
            continue
        require(not t["fast"] and t["entry"] == old.start_minute and t["exit"] >= old.end_minute, "LATER")
        px.update(clock=int(timing), cash=int(diff != 0), same_net=int(diff == 0), same_bar=int(not timing), delta=diff)
        rows.append(
            [
                key,
                t["contract"],
                "多" if t["side"] == 1 else "空",
                point(t["entry"]),
                point(old.end_minute),
                point(t["exit"]),
                EXITS[old.reason],
                EXITS[t["why"]],
                int(timing),
                int(diff != 0),
                cny(earlier),
                cny(t["net"]),
                cny(diff),
            ]
        )
    m = b["matched"]
    require(
        px["delta"] == m["advantage"]
        and px["clock"] == len(b["orders"]) - m["unchanged"]
        and px["cash"] == m["better"] + m["worse"],
        "CLOCK_COST",
    )
    return px, rows


def positive(a, year=2025):
    return sum(v for y, v in a["annual"].items() if int(y) <= year) > 0


def distinct_breaches(accounts):
    return {(t["p"], t["entry"], t["side"], t["exit"], t["net"]) for b in accounts for t in b["orders"] if t["breach"]}


def summarize(books):
    a = [b["metrics"]["base"] for b in books]
    s = [b["metrics"]["stress"] for b in books]
    total = Counter()
    for m in a:
        total.update(trades=m["trades"], traded=int(m["trades"] > 0), breach=m["breach"])
        require(m["net"] == m["gross"] - m["fee"] - m["slip"] and min(m["fee"], m["slip"]) >= 0, "WEDGE")
    return [
        len(a),
        total["traded"],
        total["trades"],
        sum(t["end"] > t["begin"] for b in books for t in b["orders"]),
        total["breach"],
        len(distinct_breaches(books)),
        sum(m["gross"] > 0 for m in a),
        sum(m["gross"] > m["fee"] for m in a),
        sum(m["net"] > 0 for m in a),
        sum(m["net"] > 0 for m in s),
        sum(b["metrics"]["delay"]["net"] > 0 for b in books),
        sum(m["ex3"] > 0 for m in a),
        sum(m["ex3"] > 0 for m in s),
        sum(positive(m) for m in a),
        sum(positive(m) for m in s),
        sum(positive(m) and m["annual"]["2026"] > 0 for m in a),
        sum(m["net"] > max(m["annual"].values()) for m in a),
        *[sum(b["gate"][k] for b in books) if all("gate" in b for b in books) else "" for k in ("economic", "strong")],
    ]


def unique_events(books):
    opens = Counter()
    directions = set()
    exits = Counter()
    for b in books:
        for t in b["orders"]:
            k = (t["contract"], t["entry"])
            opens[k] += 1
            directions.add((*k, t["side"]))
            exits[t["why"]] += 1
    return [
        opens.total(),
        len(opens),
        len(directions),
        f"{opens.total() / len(opens):.3f}" if opens else "",
        max(opens.values(), default=0),
        *[exits[k] for k in ("stop", "time", "roll", "cut")],
    ]


def opportunity(p, data, books):
    raw, n, signs, signal, conflict = 0, 0, 0, 0, 0
    for i, row in enumerate(data.rows):
        if not WEEK[i] or p not in row:
            continue
        sides = [v for v, _ in row[p].votes.values() if v]
        n += 1
        raw += len(sides)
        signs += len(set(sides))
        conflict += int(len(set(sides)) > 1)
        signal += bool(sides)
    flow = sum((Counter(b["metrics"]["base"]["stages"]) for b in books), Counter())
    unique = unique_events(books)
    require(
        flow["available"] == n * len(IDEAS)
        and raw == flow["signals"]
        and unique[0] == flow["trades"]
        and unique[1] <= signal <= signs <= raw
        and signs == signal + conflict,
        "OBSERVATIONS",
    )
    return [
        n,
        signal,
        conflict,
        signs,
        raw,
        *[flow[k] for k in ("held", "budget", "capital", "band", "empty")],
        *unique,
        sum(b["metrics"]["base"]["breach"] for b in books),
    ]


def typical(values):
    # Median of integer fen, one extra decimal place for an even group.
    return f"{median(values) / 100:.3f}" if values else ""


def turnover(group):
    paired = [b for b in group if b["metrics"]["base"]["trades"] or b["controls"]["daily"]["base"]["trades"]]
    a = [b["metrics"]["base"] for b in paired]
    d = [b["controls"]["daily"]["base"] for b in paired]
    stress = [(b["metrics"]["stress"]["net"], b["controls"]["daily"]["stress"]["net"]) for b in paired]
    diff = [b["differences"]["daily"] for b in paired]
    n = [q["net"] for q in diff]
    holds = [b["matched"] for b in paired]
    changed = sum(m["trades"] - v["unchanged"] for m, v in zip(a, holds, strict=True))
    require(0 <= changed <= sum(v["slow"] for v in holds), "HOLD")
    return [
        len(paired),
        sum(m["net"] > 0 for m in d),
        sum(m["net"] > 0 for m in a),
        sum(y > 0 for x, y in stress),
        sum(x > 0 for x, y in stress),
        sum(m["trades"] for m in d),
        sum(m["trades"] for m in a),
        *[typical([m["fee"] + m["slip"] for m in x]) for x in (d, a)],
        *[typical([q[k] for q in diff]) for k in ("cost_saved", "gross", "net")],
        sum(v > 0 for v in n),
        sum(v < 0 for v in n),
        n.count(0),
        sum(x > y for x, y in stress),
        sum(m["net"] < 0 and u["net"] < 0 and q["cost_saved"] > 0 for m, u, q in zip(a, d, diff, strict=True)),
        sum(m["net"] > 0 > u["net"] for m, u in zip(a, d, strict=True)),
        sum(m["net"] < 0 < u["net"] for m, u in zip(a, d, strict=True)),
        sum(v["slow"] for v in holds),
        changed,
        *[sum(b["movement"][k] for b in paired) for k in ("cash", "same_bar", "same_net")],
        sum(v["better"] for v in holds),
        sum(v["worse"] for v in holds),
    ]


def release(check=False):
    result = results()
    primary = list(result["primary"].values())
    single = [b for b in primary if b["product"] != "all"]
    groups = dict(
        single=single,
        common=[b for b in primary if b["product"] == "all"],
        all=primary,
        annual=list(result["annual"].values()),
    )
    data = load()
    examples = []
    for key, b in result["primary"].items():
        b["movement"], rows = duration_cash(data, key, b)
        examples.extend(rows)
    save("duration-change", DURATION, examples, check)
    report = []
    alternatives = []
    clocks = []
    for code, items in groups.items():
        report.append(["总体", NAMES[code], "全部", *summarize(items)])
        if code in ("single", "common"):
            alternatives.append([NAMES[code], *turnover(items)])
    for h in (*STOPS, "any"):
        chosen = [b for b in single if h == "any" or b["stop"] == h]
        label = "全部" if h == "any" else TYPES[h]
        report.append(["单品种", NAMES["single"], label, *summarize(chosen)])
        if h != "any":
            alternatives.append([NAMES["single"] + " · " + label, *turnover(chosen)])
        for p in PRODUCTS:
            items = [b for b in chosen if b["product"] == p]
            report.append(["品种", MARKETS[p], label, *summarize(items)])
            if h != "any":
                clocks.append([MARKETS[p], p, label, *opportunity(p, data, items)])
            else:
                alternatives.append([MARKETS[p], *turnover(items)])
        for idea in IDEAS:
            items = [b for b in chosen if b["idea"] == idea]
            report.append(["规则", title("all", idea), label, *summarize(items)])
            if h == "any":
                alternatives.append([title("all", idea), *turnover(items)])
    save("groups", GROUPS, report, check)
    save("opportunities", CLOCKS, clocks, check)
    save("frequency", POLICY, alternatives, check)
    print("groups", len(report), "exposure", len(clocks), "clocks", len(alternatives))


if __name__ == "__main__":
    opt = argparse.ArgumentParser()
    opt.add_argument("--check", action="store_true")
    release(opt.parse_args().check)
