"""Inspect profit concentration of the retry and earlier-year ranking diagnostics, without selecting a rule."""

from __future__ import annotations
import argparse
from market_scope import HERE, NAMES, PRODUCTS, read, require, publish, src
from cashbook import operate, TRACK
from entry_diagnostics import retry, DEST as OPPORTUNITIES
from conditional import RESULT as CONDITIONAL
from specialized_eval import archive_series
from specialized_rules import studies
from specialized_tables import NAMES_CASE, money, save_table
from subbar_compare import revised

DETAIL = HERE / "retry-details.json.gz"


def describe(m):
    annual = m["annual"]
    require(
        sum(annual.values()) == m["net"] == m["gross"] - m["fee"] - m["slip"]
        and m["trades"] == sum(m["counts"].values()),
        "CASH_COMPONENTS",
    )
    return [
        m["trades"],
        m["overnight_trades"],
        m["winrate"],
        m["factor"],
        *[money(m[k]) for k in ("gross", "fee", "slip", "net")],
        m["pct"],
        money(m["dd"]),
        m["dd_pct"],
        money(m["worst"]),
        m["breach"],
        m["margin_call"],
        m["incomplete"],
        money(m["ex1"]),
        money(m["ex3"]),
        sum(v > 0 for v in annual.values()),
        money(m["net"] - max(annual.values())),
        *[money(annual[y]) for y in sorted(annual)],
    ]


def columns(first):
    return (
        "成交笔数 隔夜笔数 胜率% 盈利因子 毛额元 手续费元 滑点元 净额元 收益率% 日末最大回撤元 回撤% 最差单笔元 超限笔数 保证金异常 路径未完成 去最佳一笔元 去最佳三笔元 盈利年数 去最佳一年元".split()
        + [str(y) + "元" for y in range(first, 2026)]
        + ["2026至12月21日元"]
    )


def detail(a, b, expected, original, p, k):
    primary_days = {v.begin for v in a.orders}
    repeat_days = {v.begin for v in b.orders}
    extra = [t for t in b.orders if isinstance(original[t.begin]["events"][p][k]["paths"]["base"], str)]
    require(
        all(original[t.begin]["events"][p][k]["paths"]["base"] in ("empty", "band") for t in extra),
        "INVALID_REPEAT",
    )
    require(
        (expected["trades"], expected["net"], expected["breach"], expected["incomplete"], expected["dd"])
        == tuple(b.metric[v] for v in ("trades", "net", "breach", "incomplete", "dd"))
        and len(extra) == expected["retried"]
        and sum(t.priced.net for t in extra) == expected["retry_net"],
        "RETRY_MISMATCH",
    )
    return dict(
        primary=a.metric["net"],
        new=len(repeat_days - primary_days),
        displaced=len(primary_days - repeat_days),
        later=len(extra),
        later_pnl=expected["retry_net"],
        metric=b.metric,
    )


def review(raw, finer, obs):
    results = {}
    rows = []
    pace = src.Pacer()
    for clock, original, tag in (("15m", raw, "retry"), ("5m", finer, "five_retry")):
        seq = retry(original)
        group = {}
        for p in PRODUCTS:
            by_rule = {}
            for study in studies(p):
                k = study.key
                pair = {}
                for case in ("base", "stress"):
                    a = operate(original, p, k, case=case)
                    b = operate(seq, p, k, case=case)
                    expected = obs[p]["rules"][k][tag][case]
                    r = detail(a, b, expected, original, p, k)
                    require(expected["displaced"] == r["displaced"], "UNCHANGED_ORIGIN")
                    rows.append(
                        [
                            NAMES[p],
                            p,
                            study.title,
                            k,
                            clock,
                            NAMES_CASE[case],
                            a.metric["trades"],
                            money(r["primary"]),
                            r["new"],
                            r["displaced"],
                            r["later"],
                            money(r["later_pnl"]),
                            money(b.metric["net"] - r["primary"]),
                            *describe(b.metric),
                        ]
                    )
                    pair[case] = r
                by_rule[k] = pair
                pace.pace()
            group[p] = by_rule
        results[clock] = group
    return results, rows


def candidates(data):
    rows = []
    for p in PRODUCTS:
        result = data[p]
        fitted = sum(r["status"] == "fitted" for r in result["fits"].values())
        for title, key, count in (("仅正预测", "selected", "proposals"), ("同条件最小风险", "reference", "possible")):
            for clock, tag in (("15m", "quarter"), ("5m", "five")):
                for case in TRACK:
                    m = result[key][tag][case]
                    rows.append([NAMES[p], p, title, fitted, result[count], clock, NAMES_CASE[case], *describe(m)])
    return rows


def run(check=False):
    raw, _ = archive_series()
    finer = revised(raw, read(HERE / "subbar-edits.json.gz"))
    results, rows = review(raw, finer, read(OPPORTUNITIES))
    require(len(rows) == 280, "RETRY_ROWS")
    publish(DETAIL, results, check)
    save_table(
        "retry-robustness.csv",
        "品种 代码 规则 标识 执行周期 情景 原笔数 原净额元 新增入场日数 被挤出入场日数 重试成交数 重试成交自身净额元 全账户变化元".split()
        + columns(2021),
        rows,
        check,
    )
    others = candidates(read(CONDITIONAL))
    require(len(others) == 160, "CHOICE_ROWS")
    save_table(
        "conditional.csv",
        "品种 代码 算法 已拟合年数 拟开仓天数 执行周期 情景".split() + columns(2023),
        others,
        check,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
