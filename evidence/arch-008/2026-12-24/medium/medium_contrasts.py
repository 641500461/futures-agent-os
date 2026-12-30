"""Historical conditional diagnostics. Rejected signals and opposite legs can never fund a later decision."""

from __future__ import annotations
import argparse
import csv
from collections import Counter, defaultdict
from decimal import Decimal
from io import StringIO
from medium_book import Policy, run, price, Result
from medium_data import load
from medium_eval import results, trades
from medium_source import HERE, WEEK, START, STOPS, limit, require, read, publish
from medium_labels import MARKETS, TYPES, SCENARIOS, cny, title

STATUS = dict(trades="已成交", held="持仓中", budget="预算不足", capital="保证金不足", band="开盘越界", empty="无量")
CONTRASTS = (
    ("avoid", "trend"),
    ("switch", "trend"),
    ("switch", "avoid"),
    ("follow", "trend"),
    ("follow", "cross"),
    ("blend", "trend"),
    ("blend", "cross"),
)
HEADER = "编号 品种 规则 初始保护 原始状态 次数 同开盘可比数 其中越界 其中无量 预估风险均值元 毛额均值元 成本均值元 净额均值元 加压均值元 反向均值元 加压反向均值元 优于反向笔数 反向持平笔数 加压优于反向笔数 两边都亏 其中相同亏损"
SWITCHES = "代码 品种 参照 试验 初始保护 情景 原笔数 新笔数 相同笔数 去除笔数 新增笔数 相同净额元 去除净额元 新增净额元 原毛额元 新毛额元 节省成本元 原净额元 新净额元 净变化元"


def clean_number(cash, n):
    return f"{Decimal(cash) / (100 * n):.4f}" if n else ""


def frozen_entry(p, r, stop, side, fast):
    key = "fast" if fast else "main"
    fwd, rev = (r.paths[stop[0] + ("+" if x == 1 else "-") + key] for x in (side, -side))
    if isinstance(fwd, str) or isinstance(rev, str):
        require(fwd == rev and fwd in ("band", "empty"), "DIFFERENT_MATCH")
        return fwd
    a, b = Result(*fwd), Result(*rev)
    require(a.start_minute == b.start_minute and a.in_tick == b.in_tick, "DIFFERENT_OPEN")
    gross = sum(a.marks)
    net = price(p, a, "base").net
    return dict(
        gross=gross,
        cost=gross - net,
        voted=net,
        opposite=price(p, b, "base").net,
        net_stress=price(p, a, "stress").net,
        rev_stress=price(p, b, "stress").net,
        duration=len(a.marks) - 1,
        risk=r.checks[STOPS.index(stop)][0],
    )


def classify(data, policy, book):
    """Rebuild the prior gate first, then inspect each hypothetical paired result."""
    p, idea, stop = policy.product, policy.idea, policy.stop
    require(p != "all" and policy.funded and not policy.daily and not policy.quick, "COMPARATOR")
    fills = {t["begin"]: t for t in trades(book)}
    held = -1
    cash = START
    stages = Counter()
    buckets = defaultdict(list)
    for i, group in enumerate(data.rows):
        if not WEEK[i] or p not in group:
            continue
        r = group[p]
        side, fast = r.votes[idea]
        if not side:
            continue
        risk, margin = r.checks[STOPS.index(stop)]
        if i <= held:
            status = "held"
        elif risk > limit(cash):
            status = "budget"
        elif margin > cash:
            status = "capital"
        else:
            status = "trades"
        isolated = frozen_entry(p, r, stop, side, fast)
        if status == "trades" and isinstance(isolated, str):
            status = isolated
        stages[status] += 1
        buckets[status].append(isolated)
        if status == "trades":
            t = fills.pop(i)
            held = i + isolated["duration"]
            require(
                t["side"] == side
                and t["fast"] == fast
                and t["net"] == isolated["voted"]
                and t["before"] == cash
                and t["end"] == held
                and t["gross"] == isolated["gross"],
                "FILL",
            )
            cash += t["net"]
    flow = book.metric["stages"]
    require(
        not fills
        and cash == START + book.metric["net"]
        and stages.total() == flow.get("signals", 0)
        and all(stages[k] == flow.get(k, 0) for k in STATUS),
        "GATE_CHECK",
    )
    return stages, buckets


def conditional(sample):
    values = [t for t in sample if isinstance(t, dict)]
    n = len(values)
    totals = [
        clean_number(sum(t[k] for t in values), n)
        for k in ("risk", "gross", "cost", "voted", "net_stress", "opposite", "rev_stress")
    ]
    return [
        len(sample),
        n,
        sample.count("band"),
        sample.count("empty"),
        *totals,
        sum(t["voted"] > t["opposite"] for t in values),
        sum(t["voted"] == t["opposite"] for t in values),
        sum(t["net_stress"] > t["rev_stress"] for t in values),
        sum(max(t["voted"], t["opposite"]) < 0 for t in values),
        sum(t["voted"] == t["opposite"] < 0 for t in values),
    ]


def retention(original, alternative):
    def index(seq):
        collection = {(v["entry"], v["p"], v["side"], v["fast"], v["stop"]): (v["exit"], v["net"]) for v in seq}
        require(len(seq) == len(collection), "DUPLICATE_TRADE")
        return collection

    a, b = index(original), index(alternative)
    both = a.keys() & b.keys()
    old = a.keys() - both
    new = b.keys() - both
    require(all(a[k] == b[k] for k in both), "CHANGED_MATCH")
    old_net = sum(a[k][1] for k in old)
    new_net = sum(b[k][1] for k in new)
    return dict(
        same=len(both),
        dropped=len(old),
        added=len(new),
        common_net=sum(a[k][1] for k in both),
        old_net=old_net,
        new_net=new_net,
        delta=new_net - old_net,
    )


def save(name, header, rows, check):
    fields = header.split()
    require(len(set(fields)) == len(fields) and all(len(r) == len(fields) for r in rows), "CONTRAST_WIDTH")
    buf = StringIO()
    csv.writer(buf, lineterminator="\n").writerows([fields, *rows])
    publish(HERE / (name + ".csv"), buf.getvalue().encode("utf-8-sig"), check)


def study(check=False):
    require("opposite" in read(HERE / "diagnostic-plan.json")["isolated"], "PLAN")
    books = results()["primary"]
    cases = {}
    data = load()
    detail = []
    changes = []
    for key, b in sorted(books.items()):
        p, k, h = key.split("/")
        policy = Policy(p, k, h)
        for case in ("base", "stress"):
            result = run(data, policy, case)
            require(result.metric == b["metrics"][case], "LEDGER_REVISION")
            cases[p, k, h, case] = trades(result)
            if p != "all" and case == "base":
                stages, buckets = classify(data, policy, result)
                for status, label in STATUS.items():
                    require(len(buckets[status]) == stages[status], "CATEGORY")
                    detail.append([key, MARKETS[p], title(p, k), TYPES[h], label, *conditional(buckets[status])])
    for p in MARKETS:
        for new, old in CONTRASTS:
            for h in STOPS:
                for case in ("base", "stress"):
                    before, after = (books["/".join((p, x, h))]["metrics"][case] for x in (old, new))
                    d = retention(cases[p, old, h, case], cases[p, new, h, case])
                    saved = before["fee"] + before["slip"] - after["fee"] - after["slip"]
                    require(
                        d["delta"] == after["net"] - before["net"] == after["gross"] - before["gross"] + saved
                        and d["common_net"] + d["old_net"] == before["net"],
                        "CONTROL_NET",
                    )
                    changes.append(
                        [
                            p,
                            MARKETS[p],
                            title(p, old),
                            title(p, new),
                            TYPES[h],
                            SCENARIOS[case],
                            before["trades"],
                            after["trades"],
                            d["same"],
                            d["dropped"],
                            d["added"],
                            *(
                                cny(t)
                                for t in (
                                    d["common_net"],
                                    d["old_net"],
                                    d["new_net"],
                                    before["gross"],
                                    after["gross"],
                                    saved,
                                    before["net"],
                                    after["net"],
                                    d["delta"],
                                )
                            ),
                        ]
                    )
    require((len(detail), len(changes)) == (1200, 308), "CONTRAST_COUNT")
    save("same-open", HEADER, detail, check)
    save("switches", SWITCHES, changes, check)
    print(
        "single-market candidates",
        sum(t[5] for t in detail),
        "paired openings",
        sum(t[6] for t in detail),
        "switch comparisons",
        len(changes),
    )


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    study(arg.parse_args().check)
