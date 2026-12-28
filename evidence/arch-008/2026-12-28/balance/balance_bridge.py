"""Explain the cash effect of a changed rule or membership, including trades displaced later on."""

from __future__ import annotations

import argparse
from balance_rules import SPECS, STRESS_BOOKS, POINTS, NAMES, BOTH, STARTS, HERE, read, publish, require, build, src
from balance_eval import PAIR
from balance_diagnostics import AUDIT
from protect_book import operate
from protect_diagnostics import match, fill_change
from protect_labels import FLOW, CASES, amount as money, content, EXITED
from protect_tables import changes
from swing_book import stamp

OUTPUT = HERE / "bridge.json.gz"
FOCUS = (*STRESS_BOOKS, "AV.CA.HS.FL.YC.one", POINTS[0])
KEYS = {*FOCUS, "AV", "CR", "AM", "HS", "FL", "YC", POINTS[1].replace("one", "two")}


def trace(x, spec, c, y):
    log = []
    b = operate(x, spec, c, first=y, journal=log)
    states = {}
    attempted = {}
    for d, p, k, code, _, _ in log:
        if code in ("trades", "band", "empty"):
            attempted.setdefault(d, []).append(p)
        states[d, p] = code
    require(len(states) == len(log), "UNIQUE_PROPOSAL")
    for t in b.orders:
        for d in b.days[t.begin + 1 : t.end + 1]:
            attempted.setdefault(d, []).append(t.products[0])
    return b, states, attempted


def rebook(first, last, expected):
    a, one, past = first
    b, two, now = last
    left = {match(t): t for t in a.orders}
    right = {match(t): t for t in b.orders}
    require(a.days == b.days and fill_change(a, b) == expected, "CONTROL")
    out = []
    total = unchanged = 0
    for k in sorted(left.keys() | right.keys(), key=lambda k: (k[2], k[0])):
        p, contract, entry, side = k
        u, v = left.get(k), right.get(k)
        if u and v and u.leg.end == v.leg.end and u.priced == v.priced:
            unchanged += 1
            continue
        d = a.days[(u or v).begin]
        original = u.priced.net if u else 0
        new = v.priced.net if v else 0
        total += new - original
        code = "changed" if u and v else "extra" if v else "lost"
        status = one.get((d, p), "absent") if not u else two.get((d, p), "absent") if not v else None
        holders = (past if not u else now).get(d, []) if status in ("competing", "direction", "joint", "held") else []
        require(status != "trades" and (not status or status not in ("competing", "held") or holders), "DISPLACED")
        out.append(
            dict(
                p=p,
                day=d,
                contract=contract,
                entry=entry,
                side=side,
                before=original if u else None,
                after=new if v else None,
                kind=code,
                reason=status,
                others=holders,
                exit1=u.leg.end if u else None,
                exit2=v.leg.end if v else None,
                rule1=u.leg.reason if u else None,
                rule2=v.leg.reason if v else None,
                delta=new - original,
            )
        )
    require(total == b.cash - a.cash == expected["delta"] and unchanged == expected["identical"], "BRIDGE")
    return dict(**expected, rows=out)


def write(outputs, check):
    totals = []
    detail = []
    for year, costs in outputs.items():
        for c, entries in costs.items():
            for title, bridge in entries.items():
                base = {"起点": year, "成本": CASES[c], "替换顺序": title}
                totals.append({**base, **changes(bridge)})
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
    publish(OUTPUT, outputs, check)
    publish(HERE / "bridge.csv", content(totals), check)
    publish(HERE / "bridge-detail.csv", content(detail), check)
    print("Fill bridges and changed trades", len(totals), len(detail), flush=True)


def evaluate(check=False):
    x, _ = build()
    cmp = read(PAIR)
    audit = read(AUDIT)
    pace = src.Pacer()
    outputs = {}
    for y in STARTS:
        year = str(y)
        outputs[year] = {}
        for c in BOTH:
            out = outputs[year][c] = {}
            traces = {}

            def get(n):
                if n not in traces:
                    traces[n] = trace(x, SPECS[n], c, y)
                return traces[n]

            for n in FOCUS:
                for p, t in audit[year][c][n]["without"].items():
                    after = trace(x, SPECS[n].without(p), c, y)
                    out[n + ">without " + p] = rebook(get(n), after, t["bridge"])
                pace.pace()
            for key, v in cmp[year].items():
                if v["to"] in KEYS or v["from"] in KEYS:
                    out[key] = rebook(get(v["from"]), get(v["to"]), v[c]["change"])
                pace.pace()
    write(outputs, check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
