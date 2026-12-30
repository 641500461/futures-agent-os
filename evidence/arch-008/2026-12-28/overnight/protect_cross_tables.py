"""Complete portfolio contrasts including unprofitable cells, jointly corrected bounds and exclusions."""

from __future__ import annotations

import argparse
from collections import defaultdict
from protect_rules import HERE, NAMES, PRODUCTS, HOG, read, publish, require
from protect_cross import SCOPE, STORE, ATTR, STARTS, BOTH, PLAN, FAMILY, CONTROL
from protect_dependence import OUTPUT
from protect_labels import CASES, SEATS, FAIL, amount as money, content
from protect_tables import basics, tails, limits

AXIS = {"pp": "聚丙烯", "cu": "沪铜", "hog": "生猪", "slots": "持仓限制"}
METRICS = {
    "net": "净额",
    "after_both": "先去年再去三笔后",
    "dd": "回撤",
    "exhog": "不含生猪净额",
    "missed": "漏单最差净额",
}


def declaration(n):
    pp, cu, lh, slots = n.split("-")
    return {
        "组合": n,
        "聚丙烯": pp,
        "沪铜": cu,
        "生猪": lh,
        "棉花": "FC",
        "豆油": "YC",
        "仓位": SEATS[slots],
        "主研究重复对照": CONTROL.get(n, ""),
        "补充预设": int(n == PLAN["probe"]),
    }


def accounts(rows, values, extras, year, c):
    for n, spec in SCOPE.items():
        v = values[n]
        g = v["gate"]
        m = v["metrics" if year == 2021 else "recent"][c]
        bounds = v["bounds" if year == 2021 else "recent_bounds"][c]
        extra = extras["details"][n]
        omit = extra["skips"]
        head = {**declaration(n), "起点": year, "成本": CASES[c]}
        rows["cross"].append(
            {
                **head,
                **basics(m),
                **tails(m),
                **limits(bounds),
                "生猪贡献元": money(extra["parts"][HOG]["net"]),
                "去生猪重放元": money(extra["parts"][HOG]["without"]),
                "任去一种仍盈利且无超限": int(extra["resilient"]),
                "十种漏单最差净额元": money(omit["minimum"]),
                "漏单后每年均正的起点数": omit["all_years"],
                "经济与重启过关": int(g["cost_and_tail"]),
                "全项过关": int(g["full"]),
                "未过项目": "、".join(FAIL[k] for k in g["failed"]),
            }
        )
        for p in PRODUCTS:
            q = extra["parts"][p]
            rows["cross-removal"].append(
                {
                    **head,
                    "移除品种": NAMES[p],
                    "原净额元": money(m["net"]),
                    "成交": q["trades"],
                    "贡献元": money(q["net"]),
                    "跨日毛额元": money(q["jump"]),
                    "替代交易影响元": money(q["replacement"]),
                    "去掉后元": money(q["without"]),
                    "去掉后回撤元": money(q["without_dd"]),
                    "去掉后再剔除元": money(q["without_tail"]),
                    "风险无超限": int(q["without_clean"]),
                }
            )


def comparisons(rows, a, y, c):
    for z in a["groups"]:
        for k, name in METRICS.items():
            b = z["differences"][k]
            rows["cross-effects"].append(
                {
                    "起点": y,
                    "成本": CASES[c],
                    "只改变": AXIS[z["axis"]],
                    "原": z["source"],
                    "后": z["target"],
                    "指标": name,
                    "对数": z["count"],
                    "增": b["up"],
                    "平": b["flat"],
                    "减": b["down"],
                    "最小变化元": money(b["lo"]),
                    "中位变化元": f"{b['median'] / 100:.3f}",
                    "最大变化元": money(b["hi"]),
                }
            )
    for z in a["pairs"]:
        rows["cross-pairs"].append(
            {
                "起点": y,
                "成本": CASES[c],
                "只改变": AXIS[z["axis"]],
                "原组合": z["left"],
                "新组合": z["right"],
                "成交变化": z["trades"],
                "毛变化元": money(z["gross"]),
                "手续费变化元": money(z["fee"]),
                "滑点变化元": money(z["slip"]),
                **{name + "变化元": money(z[k]) for k, name in METRICS.items()},
            }
        )


def dependencies(rows, a, y, c):
    for n, z in a["members"].items():
        k = z["rows"][z["july"]]
        adverse = z["rows"][z["worst"]]
        rows["common-risk"].append(
            {
                "组合": n,
                "起点": y,
                "成本": CASES[c],
                "成交": len(z["rows"]),
                "共同笔数": len(a["common"]),
                "并集笔数": a["union"],
                "共同净额元": money(sum(a["net"].values())),
                "共同生猪净额元": money(a["net"][HOG]),
                "逐一漏单后仍盈利数": z["positive"],
                "逐年正数": z["steady"],
                "集中检验转负或零数": z["concentrated"],
                "漏一笔最差净额元": money(adverse["net"]),
                "漏该日": adverse["when"],
                "漏该合约": adverse["month"],
                "七月沪铜原单元": money(k["original"]),
                "该单漏掉后元": money(k["net"]),
                "该单漏掉后2024年元": money(k["year2024"]),
                "该单漏掉再剔除元": money(k["tail"]),
            }
        )
        for t in z["match"]["excerpt"]:
            rows["july"].append(
                {
                    "待查组合": n,
                    "起点": y,
                    "成本": CASES[c],
                    "实际组合": t["plan"],
                    "日期": t["day"],
                    "品种": NAMES[t["product"]],
                    "规则": t["rule"],
                    "合约": t["month"],
                    "状态": t["status"],
                    "原退出日": t["end"],
                    "净额元": money(t["net"]),
                }
            )


def run(check=False):
    record = read(STORE)
    require(record["family"] == FAMILY, "SECONDARY_FAMILY")
    extras = read(ATTR)
    singles = read(OUTPUT)
    rows = defaultdict(list)
    for y in STARTS:
        for c in BOTH:
            a = extras[str(y)][c]
            accounts(rows, record["accounts"], a, y, c)
            comparisons(rows, a, y, c)
            dependencies(rows, singles[str(y)][c], y, c)
    for name, items in rows.items():
        publish(HERE / (name + ".csv"), content(items), check)
    print("Secondary exports", {k: len(v) for k, v in rows.items()}, flush=True)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    run(a.parse_args().check)
