"""Keep primary results readable without depending on the later secondary clock comparison."""

from __future__ import annotations
import argparse
from market_scope import HERE, NAMES, PRODUCTS, read, require
from specialized_tables import market, summary_label, money, save_table
from specialized_eval import TARGET, archive_series
from entry_diagnostics import attribute, rank
from specialized_rules import studies


def run(check=False):
    data, _ = archive_series()
    metric = read(TARGET)["fixed"]
    window = read(HERE / "weekly-history.json")
    rows = []
    aggregate = []
    for p in PRODUCTS:
        items = metric[p]["budget"]
        ac = {k: {"account": attribute(data, p, k)} for k in items}
        facts = market(data, p, {"rules": ac})
        count = facts["signals"]
        passed = sum(q["test"]["strong"] for q in items.values())
        num_positive = sum(q["metrics"]["base"]["net"] > 0 for q in items.values())
        name = rank(items)
        e = next((v for v in studies(p) if v.key == name), None)
        show = items[name]["metrics"] if e else None
        aggregate.append(
            [
                NAMES[p],
                p,
                count["actionable"],
                count["budget"],
                count["band"],
                count["empty"],
                count["trades"],
                num_positive,
                passed,
                money(facts["medians"]["single"]),
                money(facts["medians"]["curve"]),
                money(facts["medians"]["pair"]),
                e.title if e else "无成交",
                show["base"]["trades"] if e else "",
                *[money(show[scenario]["net"]) if show else "" for scenario in ("base", "stress", "combined")],
                money(show["base"]["ex3"]) if e else "",
                facts["profile"],
            ]
        )
        for t in studies(p):
            k = t.key
            m = items[k]["metrics"]
            a = m["base"]
            b = ac[k]["account"]
            q = window[p][k]
            require(b["stages"].get("trades", 0) == a["trades"], "ACTIVITY_TABLE")
            rows.append(
                [
                    NAMES[p],
                    p,
                    t.title,
                    k,
                    t.memo,
                    b["actionable"],
                    *[b["stages"].get(case, 0) for case in ("budget", "band", "empty")],
                    a["trades"],
                    a["overnight_trades"],
                    a["winrate"],
                    a["factor"],
                    *[money(a[q]) for q in ("gross", "fee", "slip", "net")],
                    a["pct"],
                    money(a["dd"]),
                    a["dd_pct"],
                    a["breach"],
                    money(a["ex3"]),
                    money(m["stress"]["net"]),
                    money(m["combined"]["net"]),
                    sum(v > 0 for v in a["annual"].values()),
                    *[money(v) for _, v in sorted(a["annual"].items())],
                    q["pct_52"],
                    q["longest_without"],
                    summary_label(items[k]),
                ]
            )
    save_table(
        "products.csv",
        "品种 标识 空仓时信号 超预算 价格偏离 开盘无量 成交数 扣费后盈利规则数 历史通过数 方向事前风险中位元 跨期事前风险中位元 跨品种事前风险中位元 回看展示项 展示项笔数 展示项净额元 展示项加压元 展示项延迟并加压元 展示项剔除最佳三笔元 特点与假设".split(),
        aggregate,
        check,
    )
    save_table(
        "primary.csv",
        "品种 代码 规则 标识 假设 空仓信号 预算拦截 价格偏离 开盘无量 成交数 其中跨日 胜率% 盈利因子 毛额元 手续费元 滑点元 净额元 收益率% 最大回撤元 回撤% 超限笔数 剔除最佳三笔元 加压元 延迟并加压元 盈利年数 2021元 2022元 2023元 2024元 2025元 2026至12月21日元 盈利的52周窗口占比% 最长无开仓周数 结论".split(),
        rows,
        check,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
