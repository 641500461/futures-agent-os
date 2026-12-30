"""Attribute an execution difference to entry, exit pricing, fee or a displaced later trade."""

from __future__ import annotations

from collections import Counter
import argparse
from market_scope import HERE, PRODUCTS, NAMES, prior, read, require
from specialized_eval import archive_series
from specialized_rules import studies
from specialized_tables import save_table, money, MODE, NAMES_CASE
from subbar_compare import revised
from cashbook import operate, path_key, TRACK
from swing_book import stamp


def reason(a, b, old, new):
    if not a and isinstance(old, str):
        return "原时段未匹配"
    if not a:
        return "占仓或预算变化后新增"
    if not b and new == "empty":
        return "开仓首五分钟缺少共同成交"
    if not b and isinstance(new, str):
        return "五分钟无法匹配或核价"
    if not b:
        return "占仓或预算变化后挤出"
    if a.leg.reason != b.leg.reason:
        return "退出方式变化"
    if a.leg.gap != b.leg.gap:
        return "止损穿透判断变化"
    if a.leg.end != b.leg.end:
        return "退出时段细分"
    if a.leg.marks != b.leg.marks:
        return "价格路径变化"
    return "费用差异"


def changes(raw, finer, p, study, scope, case):
    older = operate(raw, p, study.key, scope, case)
    current = operate(finer, p, study.key, scope, case)
    before = {t.begin: t for t in older.orders}
    after = {t.begin: t for t in current.orders}
    output = []
    impact = 0
    for i in sorted(before.keys() | after.keys()):
        a, b = before.get(i), after.get(i)
        if a and b and a.priced == b.priced:
            continue
        left = raw[i]["events"][p][study.key]["paths"][path_key(case)]
        right = finer[i]["events"][p][study.key]["paths"][path_key(case)]
        delta = (b.priced.net if b else 0) - (a.priced.net if a else 0)
        impact += delta
        output.append(
            [
                NAMES[p],
                p,
                study.title,
                study.key,
                MODE[scope],
                NAMES_CASE[case],
                raw[i]["day"],
                stamp((a or b).leg.start),
                "/".join((a or b).months),
                reason(a, b, left, right),
                stamp(a.leg.end) if a else "",
                stamp(b.leg.end) if b else "",
                money(a.priced.net) if a else "",
                money(b.priced.net) if b else "",
                money(delta),
            ]
        )
    require(impact == current.cash - older.cash, "RECONCILE_DIFFERENCE")
    return output


def verify(check=False):
    raw, _ = archive_series()
    finer = revised(raw, read(HERE / "subbar-edits.json.gz"))
    rows = []
    for p in PRODUCTS:
        for rule in studies(p):
            for case in TRACK:
                for scope in prior.SCOPES:
                    rows.extend(changes(raw, finer, p, rule, scope, case))
    save_table(
        "execution-differences.csv",
        "品种 代码 规则 标识 资金 情景 入场交易日 原定开始时段 实际合约 差异原因 原退出时间 五分钟退出时间 原净额元 复核净额元 净额差异元".split(),
        rows,
        check,
    )
    print(Counter(r[9] for r in rows if r[4:6] == [MODE["budget"], NAMES_CASE["base"]]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    verify(parser.parse_args().check)
