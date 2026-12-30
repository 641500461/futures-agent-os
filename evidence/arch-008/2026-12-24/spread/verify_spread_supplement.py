"""Independent checks on the published PP contrast, confirmation gates, matched changes and 11 cost paths."""

from __future__ import annotations

from collections import Counter, defaultdict
from spread_source import DAYS, HERE, PRODUCTS, YEARS, TIERS, read, require, INDEX, START
from verify_spread_tables import rows, money


def verify_pp():
    book = {(s["组合"], s["成本"], s["聚丙烯预算"]): s for s in rows("pp-robustness")}
    end = {(s["组合"], s["成本"], s["聚丙烯预算"]): s for s in rows("pp-history") if s["截至"] == DAYS[-1]}
    delta = defaultdict(Counter)
    for s in rows("pp-attribution"):
        direction = {"新增": 1, "被占用": -1}[s["变化"]]
        value = direction * money(s, "该笔净额元")
        require(value == money(s, "对变化的贡献元") and s["交易日"] <= s["平仓日"], "EFFECT")
        delta[s["组合"], s["成本"]][s["交易日"][:4]] += value
    require(len(book) == 12 and len(end) == 8, "PP_SIZE")
    for (scope, cost, policy), v in book.items():
        net = money(v, "净额元")
        annual = {str(y): money(v, f"{y}元") for y in YEARS}
        require(net == sum(annual.values()) == money(v, "毛额元") - money(v, "手续费元", "滑点元"), "PP_BREAKDOWN")
        require(net - max(0, max(annual.values())) == money(v, "去最佳年元"), "PP_YEAR")
        if policy == "增量":
            lo, hi = (book[scope, cost, k] for k in ("0.10%", "0.15%"))
            require(
                all(money(hi, k) - money(lo, k) == money(v, k) for k in ("净额元", "毛额元", "手续费元", "滑点元")),
                "PP_AMOUNTS",
            )
            require(all(delta[scope, cost][k] == x for k, x in annual.items()), "PP_INCREMENT")
        else:
            r = end[scope, cost, policy]
            require(net == money(r, "含浮动净额元") and v["成交或变动笔数"] == r["累计平仓"], "PP_END")
            require(money(v, "日末回撤元") == money(r, "日末最大回撤元"), "PP_DD")
    return len(book)


def verify_confirmations():
    accepted = set()
    moments = Counter()
    observed = Counter()
    legs = {}
    for s in rows("confirmation-signals"):
        p, k, i = s["代码"], s["编号"], INDEX[s["交易日"]]
        marker = s["处理"]
        require(i >= 62 and p in PRODUCTS and money(s, "已知计划风险元") > 0, "POINT_IN_TIME")
        observed[p, k[0], marker] += 1
        if marker == "保留":
            accepted.add((p, k, i))
            if k.startswith("P"):
                a, b = money(s, "首腿参照风险元"), money(s, "第二腿参照风险元")
                require(max(a, b) <= 2 * min(a, b) and b <= 2 * (float(s["前60日相关"]) + 1e-8) * a, "PROXY")
            elif k in ("T1", "T2", "T3"):
                require(money(s, "已知计划风险元") < money(s, "首腿参照风险元"), "CURVE_PROXY")
            else:
                require(s["日线同向"] == s["完整周同向"] == "1", "TREND_CHECK")
    for r in rows("confirmation-counts"):
        key = r["主腿"], r["组别"]
        require(not moments[key] and int(r["总信号"]) == sum(int(r[col]) for col in list(r)[4:10]), "NUMBER")
        moments[key] = int(r["总信号"])
    require(len(moments) == 30 and sum(moments.values()) == sum(observed.values()) == 14607, "SIGNALS")
    for r in rows("confirmation-pairs"):
        pair = r["代码"], r["编号"], r["成本"]
        require(r["分类"] in ("保留", "排除"), "LEG_CLASS")
        counts = legs.setdefault(pair, Counter())
        counts["trades"] += int(r["成交笔数"])
        counts["net"] += money(r, "双腿净额元")
    prior = {(r["代码"], r["检验编号"], r["情景"]): r for r in rows("cases")}
    for k, v in legs.items():
        require(v["trades"] == int(prior[k]["笔数"]) and v["net"] == money(prior[k], "净额元"), "FIXED_ECONOMICS")
    roll = {}
    for r in rows("confirmation-walk"):
        require(int(r["训练截至"][:4]) == int(r["检验年"]) - 1, "LEAKAGE")
        roll[r["代码"], r["检验年"]] = r
    require(len(roll) == 40 and len(legs) == 480, "SIDE_SCOPE")
    core = read(HERE / "confirmation-results.json.gz")
    require(core["reasons"] == dict(Counter(r["处理"] for r in rows("confirmation-signals"))), "REASONS")
    n = trades = 0
    for r in rows("confirmation"):
        p, name = r["代码"], r["编号"]
        n += 1
        res = core["accounts"][p + "/" + name]
        a, b = (res["values"][case] for case in ("base", "stress"))
        for c, x, col in (("基础成本", a, "基础"), ("费用滑点加压", b, "加压")):
            v = prior[p, name, c]
            require(money(r, col + "净额元") == x["net"] == money(v, "净额元") + money(r, col + "改善元"), "INCREMENT")
        require(int(r["保留"]) + int(r["新增"]) == int(r["成交"]) == a["trades"] == len(res["ledger"]), "RETENTION")
        require(int(r["保留"]) + int(r["挤掉"]) == int(r["原成交"]), "DISPLACEMENT")
        require(sum(v[1] for v in res["daily"]) == a["net"] and len(res["values"]) == 11, "PATH")
        offset = 0 if name != "walk" else INDEX[a["first"]]
        cash = START
        busy = -1
        for key, i, j, before, cap, amount, *_ in res["ledger"]:
            require(before == cash and busy < i <= j and (p, key, i + offset) in accepted, "ORIGINAL_SIGNAL")
            label = name if name != "walk" else roll[p, DAYS[i + offset][:4]]["使用规则"]
            rule, t = label.split("-")
            tier = int(t)
            require(key == rule and tier in TIERS and cap == min(cash * tier // 1_000_000, tier * 100), "CHOICE")
            cash += amount
            busy = j
            trades += 1
        require(cash - START == money(r, "基础净额元"), "RECEIPTS")
        if name == "walk":
            for y in map(str, YEARS[2:]):
                require(
                    money(roll[p, y], "净额元") == a["annual"][y] and money(roll[p, y], "加压净额元") == b["annual"][y],
                    "BY_YEAR",
                )
    require(n == len(core["accounts"]) == 730, "ACCOUNT_COUNT")
    return len(accepted), trades


def verify_switches():
    from spread_labels import CASELABEL

    cases = {v: k for k, v in CASELABEL.items()}
    choices = {(r["代码"], r["验证年"]): r["采用编号"] for r in rows("walk")}
    extra = {(r["代码"], r["检验年"]): r["使用规则"] for r in rows("confirmation-walk")}
    a = read(HERE / "evaluation.json.gz")["products"]
    b = read(HERE / "confirmation-results.json.gz")["accounts"]
    items = list(rows("selection-effects"))
    by = {(r["代码"], cases[r["成本情景"]], r["区间"]): r for r in items}
    require(len(items) == len(by) == 550, "EFFECT_COUNT")
    variants = ("原选原信号", "原选新信号", "新选原信号", "新选新信号")
    for p in PRODUCTS:
        for key in cases.values():
            old, new = a[p]["scores"]["walk"]["metrics"][key], b[p + "/walk"]["values"][key]
            totals = Counter()
            for year in [*map(str, YEARS[2:]), "合计"]:
                r = by[p, key, year]
                x, y, z, t = [money(r, v + "元") for v in variants]
                change = money(r, "总差额元")
                require(
                    t - x == change == money(r, "先改选择元", "再改信号元") == money(r, "先改信号元", "再改选择元"),
                    "ORDERS",
                )
                require(
                    x + t - z - y == money(r, "交互元")
                    and y - x == money(r, "先改信号元")
                    and z - x == money(r, "先改选择元"),
                    "INTERACTION",
                )
                if year == "合计":
                    require(t == new["net"] and x == old["net"], "WHOLE_PATH")
                    require(
                        all(int(r[k]) == v if k.endswith("笔数") else money(r, k) == v for k, v in totals.items()),
                        "SUMS",
                    )
                else:
                    require(
                        r["原年度选择"] == choices[p, year]
                        and r["新年度选择"] == extra[p, year].replace("现金", "空仓"),
                        "FROZEN_CHOICES",
                    )
                    require(x == old["annual"][year] and t == new["annual"][year], "YEAR_PATH")
                    for k in r:
                        if k.endswith("笔数"):
                            totals[k] += int(r[k])
                        elif k.endswith("元"):
                            totals[k] += money(r, k)
    return len(items)


def verify_overlap():
    def name(r):
        return r["范围"], r["代码"], r["情景"]

    def event(r):
        return tuple(r[k] for k in ("开仓日", "平仓日", "仓位", "开仓时刻", "平仓时刻", "手续费元", "滑点元", "净额元"))

    counts = defaultdict(list)
    for r in rows("overlap-loss"):
        require(
            money(r, "计划风险元") <= money(r, "限额元")
            and money(r, "净额元", "限额元", "超额元") == 0
            and money(r, "超额元") > 0,
            "RISK_CHARGE",
        )
        family, p, cost = name(r)
        for code in (p, "all"):
            for level in (r["预算"], "全部"):
                counts[family, code, cost, level].append(event(r))
    summary = {}
    for r in rows("overlap"):
        key = (*name(r), r["预算"])
        require(key not in summary, "UNIQUE_SCOPE")
        summary[key] = r
        matched = counts[key]
        require(
            int(r["超限记录"]) == len(matched)
            and int(r["不同超限成交"]) == len(set(matched))
            and len({v[1] for v in matched}) == int(r["涉及平仓日"]),
            "DISTINCT_BREACH",
        )
        require(len(set(matched)) <= int(r["不同成交"]) <= int(r["成交记录"]), "EVENT_SCOPE")
    changes = defaultdict(set)
    for r in rows("overlap-events"):
        require(r["对照档"] == "0.15%" and r["情景"] == "基础成本" and r["代码"] in PRODUCTS, "CHANGE_FILTER")
        k = (*name(r), r["变化"])
        require(event(r) not in changes[k], "DUPLICATE_CHANGE")
        changes[k].add(event(r))
    checked = set()
    for r in rows("overlap-shifts"):
        k = name(r)
        new = (*k, r["对照档"])
        require(new not in checked, "DISTINCT_CHANGE")
        checked.add(new)
        a, b = summary[*k, "0.10%"], summary[new]
        require(
            (r["基准记录"], r["基准去重"]) == (a["成交记录"], a["不同成交"])
            and (r["对照记录"], r["对照去重"]) == (b["成交记录"], b["不同成交"]),
            "LEVEL_COUNTS",
        )
        kept, added, lost = map(int, (r["共同保留"], r["新增"], r["移除"]))
        require(
            added - lost == int(r["净增"]) and int(r["基准去重"]) == kept + lost and int(r["对照去重"]) == kept + added,
            "DIFFERENCES",
        )
        if r["对照档"] == "0.15%" and k[2] == "基础成本" and k[1] != "all":
            gain, loss = changes[*k, "新增"], changes[*k, "移除"]
            require(len(gain) == added and len(loss) == lost and gain.isdisjoint(loss), "DISTINCT_MOVES")
    require(len(summary) == 660 and len(checked) == 440 and counts.keys() <= summary.keys(), "OVERLAP_COUNTS")
    return len(checked), sum(map(len, changes.values()))


if __name__ == "__main__":
    print("Additional CSV checks", verify_pp(), verify_confirmations(), verify_switches(), verify_overlap())
