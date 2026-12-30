"""Attribute carried P&L, taxes, costs, and later opportunities in independently replayed ledgers."""

from __future__ import annotations

import argparse
from collections import Counter
from types import SimpleNamespace
from transfer_rules import HERE, BOTH, STARTS, SPECS, HOG, Y, CU, CF, NAMES, WINDOWS, read, publish, require, build, src
from transfer_eval import CASH
from balance_bridge import rebook, trace
from balance_diagnostics import review, complement
from protect_book import cost_and_path
from protect_diagnostics import revised_panel, match
from cashbook import price
from protect_labels import content, CASES, FLOW, EXITED, amount as money
from protect_tables import changes
from swing_book import stamp

AUDIT = HERE / "audit.json.gz"
BRIDGE = HERE / "bridge.json.gz"
EXITS = HERE / "oil.json.gz"


def per_member(b, p):
    path = [0] * len(b.days)
    for t in b.orders:
        if p in t.products:
            for j, v in enumerate(t.priced.pnl, t.begin):
                path[j] += v
    return path


def dependency(b, p):
    path = per_member(b, p)
    months = Counter()
    for d, v in zip(b.days, path, strict=True):
        months[d[:7]] += v
    total = sum(path)
    plus = sum(max(0, v) for v in months.values())
    return dict(
        total=total,
        positive=plus,
        all_losses=total - plus,
        months=months,
        remaining=b.metric["net"] - plus,
        inactive=b.metric["net"] - total,
    )


def oil_exits(x, before, after, c):
    """Price every original oil entry independently. These alternatives need not form a feasible book."""
    path, rate = cost_and_path(c)
    offset = len(x.days) - len(before.days)
    kept = {match(t): t for t in after.orders if Y in t.products}
    impacts = []
    for t in before.orders:
        if Y not in t.products:
            continue
        event = x.signals[Y][t.begin + offset]
        old, new = event["YC"], event["YT"]
        require(
            t.key == "YC"
            and old.keys() == new.keys()
            and all(old[k] == new[k] for k in old if k not in ("exit", "paths")),
            "SAME_OIL_DECISION",
        )
        original = SimpleNamespace(**old["paths"][path])
        altered = SimpleNamespace(**new["paths"][path])
        repriced = price(altered, rate)
        require(
            price(original, rate) == t.priced
            and original.start == altered.start
            and t.priced.fee_in == repriced.fee_in
            and t.priced.slip_in == repriced.slip_in,
            "SAME_OPEN",
        )
        live = kept.pop(match(t), None)
        if live:
            require(live.priced == repriced and live.leg.end == altered.end, "SAME_EXIT")
        impacts.append(
            dict(
                day=before.days[t.begin],
                contract=t.months[0],
                entry=original.start,
                side=t.side,
                before=t.priced.net,
                after=repriced.net,
                delta=repriced.net - t.priced.net,
                exit1=original.end,
                exit2=altered.end,
                reason1=original.reason,
                reason2=altered.reason,
                earlier=altered.end < original.end,
                retained=live is not None,
            )
        )
    fixed = sum(v["delta"] for v in impacts)
    omitted = -sum(v["after"] for v in impacts if not v["retained"])
    extra = sum(t.priced.net for t in kept.values())
    freed = Counter()
    for b, sign in ((before, -1), (after, 1)):
        for t in b.orders:
            if Y not in t.products:
                freed[t.products[0]] += sign * t.priced.net
    total = after.cash - before.cash
    require(fixed + extra + omitted + sum(freed.values()) == total, "EXIT_PLUS_ALLOCATION")
    return dict(
        rows=impacts,
        baseline=len(impacts),
        changed=sum(v["delta"] != 0 for v in impacts),
        fixed=fixed,
        oil_added=extra,
        oil_removed=omitted,
        other=freed,
        allocated=total - fixed,
        total=total,
    )


def write(outputs, check):
    totals = []
    detail = []
    for year, costs in outputs.items():
        for c, entries in costs.items():
            for title, bridge in entries.items():
                base = {"起点": year, "成本": CASES[c], "替换顺序": title}
                totals.append({**base, **changes(bridge)})
                if not set(title.split(">")) <= set(WINDOWS) | {"YC", "YT"}:
                    continue
                for row in bridge["rows"]:
                    detail.append(
                        {
                            **base,
                            "品种": NAMES[row["p"]],
                            "交易日": row["day"],
                            "合约": row["contract"],
                            "开仓时间": stamp(row["entry"]),
                            "方向": "多" if row["side"] > 0 else "空",
                            "变化": {"changed": "同笔改价或退出", "lost": "原有", "extra": "新增"}[row["kind"]],
                            "未成交侧原因": FLOW.get(
                                row["reason"], "无该信号或无此品种" if row["reason"] == "absent" else ""
                            ),
                            "该日占用或尝试": "/".join(NAMES[p] for p in row["others"]),
                            "原退出": stamp(row["exit1"]) if row["exit1"] else "",
                            "新退出": stamp(row["exit2"]) if row["exit2"] else "",
                            "原方式": EXITED.get(row["rule1"], ""),
                            "新方式": EXITED.get(row["rule2"], ""),
                            "原净额元": money(row["before"]),
                            "新净额元": money(row["after"]),
                            "对账户净变化元": money(row["delta"]),
                        }
                    )
    publish(BRIDGE, outputs, check)
    publish(HERE / "bridge.csv", content(totals), check)
    publish(HERE / "bridge-detail.csv", content(detail), check)
    print("Fill bridges and changed trades", len(totals), len(detail), flush=True)


def evaluate(check=False):
    cash = read(CASH)
    x, _ = build()
    prices = revised_panel(x)
    pace = src.Pacer()
    data = {}
    moves = {}
    oil = {}
    rows = []
    for y in STARTS:
        year = str(y)
        daily = cash[year]["daily"]
        expected = cash[year]["scores"]
        refs = cash[year]["paired"]
        data[year], moves[year], oil[year] = {}, {}, {}
        for c in BOTH:
            info = data[year][c] = {}
            bridges = moves[year][c] = {}
            oils = oil[year][c] = {}
            traces = {}
            for name, spec in SPECS.items():
                tr = traces[name] = trace(x, spec, c, y)
                b = tr[0]
                v = info[name] = review(x, prices, spec, y, c, expected[name][c], daily)
                for p, record in v["without"].items():
                    require(sum(per_member(b, p)) == record["contribution"], "ALLOCATED_MARKS")
                if HOG in v["without"]:
                    v["hog"] = dependency(b, HOG)
                    v["help"] = complement(per_member(b, HOG), per_member(b, CF), b.days)
                pace.pace()
            for key, d in refs.items():
                first, last = traces[d["from"]], traces[d["to"]]
                z = bridges[key] = rebook(first, last, d[c]["change"])
                if d["question"] in ("metal", "hog"):
                    val = info[d["to"]]["without"][CU if d["question"] == "metal" else HOG]
                    require(val["actual"] == z["delta"], "NET_MEMBERSHIP")
                if d["question"] == "target":
                    h = oils[key] = oil_exits(x, first[0], last[0], c)
                    require(h["total"] == z["delta"], "OIL_CONTROL")
                    for t in h["rows"]:
                        rows.append(
                            {
                                "起点": y,
                                "成本": CASES[c],
                                "原账户": d["from"],
                                "新账户": d["to"],
                                "交易日": t["day"],
                                "合约": t["contract"],
                                "开仓": stamp(t["entry"]),
                                "方向": "多" if t["side"] == 1 else "空",
                                "原平仓": stamp(t["exit1"]),
                                "新平仓": stamp(t["exit2"]),
                                "原退出": EXITED.get(t["reason1"], t["reason1"]),
                                "新退出": EXITED.get(t["reason2"], t["reason2"]),
                                "原净额元": money(t["before"]),
                                "同笔改退出元": money(t["after"]),
                                "变化元": money(t["delta"]),
                                "新组合仍开该笔": t["retained"],
                            }
                        )
                pace.pace()
            print("Rebooked", y, c, len(info), len(bridges), len(oils), flush=True)
    publish(AUDIT, data, check)
    publish(EXITS, oil, check)
    publish(HERE / "oil-exits.csv", content(rows), check)
    write(moves, check)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    evaluate(p.parse_args().check)
