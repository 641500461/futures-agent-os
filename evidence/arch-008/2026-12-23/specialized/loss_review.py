"""Identify each realized overrun and the entry or exit assumption that let it occur."""

from __future__ import annotations
from collections import Counter
import argparse
from market_scope import HERE, NAMES, PRODUCTS, read, publish, require
from specialized_eval import archive_series, TARGET
from cashbook import operate
from specialized_rules import studies
from specialized_tables import money, save_table, KINDS, NAMES_CASE, EXITS
from swing_book import stamp
from subbar_compare import revised, DEST as AUDIT


def classify(r, mode):
    if mode == "single":
        require(r.leg.reason == "stop" and r.leg.gap, "UNEXPLAINED_SINGLE")
        return "第一笔越过止损"
    if r.leg.reason == "spread":
        return "价差确认后等共同成交"
    if r.leg.reason == "roll":
        return "换月等共同成交"
    if r.leg.reason == "time":
        return "到期等共同成交"
    if r.leg.reason == "cut":
        return "样本边界等共同成交"
    raise ValueError("UNEXPLAINED_PAIR")


def breakdown(data, source, case, expected, rows):
    outcomes = Counter()
    excess = Counter()
    by_market = Counter()
    for p in PRODUCTS:
        for rule in studies(p):
            b = operate(data, p, rule.key, case=case)
            if source == "15m":
                recorded = expected["fixed"][p]["budget"][rule.key]["metrics"][case]
            else:
                recorded = expected["comparison"][p]["budget"][rule.key][case]
            require(b.metric["breach"] == recorded["breach"] and b.metric["net"] == recorded["net"], "COST_AUDIT")
            for t in b.orders:
                if -t.priced.net <= t.cap:
                    continue
                r = classify(t, rule.kind)
                amount = -t.priced.net - t.cap
                outcomes[r] += 1
                excess[r] += amount
                by_market[p] += 1
                rows.append(
                    [
                        source,
                        NAMES_CASE[case],
                        NAMES[p],
                        p,
                        rule.title,
                        rule.key,
                        KINDS[rule.kind],
                        b.days[t.begin],
                        stamp(t.leg.start),
                        stamp(t.leg.end),
                        "/".join(t.months),
                        t.side,
                        EXITS[t.leg.reason],
                        r,
                        *map(money, (t.risk, t.cap, -t.priced.net, amount)),
                        t.leg.thin,
                    ]
                )
    return dict(reasons=outcomes, excess_fen=excess, by_market=by_market)


def run(check=False):
    raw, _ = archive_series()
    fresh = revised(raw, read(HERE / "subbar-edits.json.gz"))
    rows = []
    report = {}
    for key, data, target in (("15m", raw, TARGET), ("5m", fresh, AUDIT)):
        earlier = read(target)
        report[key] = {
            case: breakdown(data, key, case, earlier, rows) for case in ("base", "stress", "delay", "combined")
        }
    publish(HERE / "overruns.json", report, check)
    save_table(
        "overruns.csv",
        "撮合粒度 情景 品种 代码 规则 标识 类别 开仓交易日 开始时间 结束时间 合约 第一腿方向 离场类型 超限原因 事前风险元 预算元 亏损元 超额元 薄量".split(),
        rows,
        check,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
