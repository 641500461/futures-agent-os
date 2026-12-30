"""Chinese evidence tables. Secondary diagnostics never feed back into shortlist.rank."""

from __future__ import annotations

import argparse
from collections import Counter
from decimal import Decimal
from statistics import median

from shortlist import (
    ARCHIVE,
    BOTH,
    COMMON,
    EQUAL,
    FAMILIES,
    NAMES,
    PRIOR,
    ROOT,
    YEARS,
    archived,
    csv_bytes,
    field,
    grid_from,
    identity,
    label,
    rank,
    read,
    recent,
    require,
    rows,
    yuan,
)
from shortlist_history import COSTS, SCOPES, frozen
from shortlist_controls import PLAN
from rotation_rules import PRIMARY, RULES, TIERS, fixed, publish

CRITERIA = (
    "两档均正",
    "近两年合计均正",
    "同年均正至少三分之二",
    "两档去三笔均正",
    "净额均超回撤",
    "延后加压正",
    "两档无超限",
)
FAMILY_NAME = dict(breakout="突破", trend_and_switch="趋势与反转", weekly="周频")
GROUPS = {"中期前一小时": 10, "中期日波幅": 10, "期限结构": 4, "波动收缩": 4}


def metrics(v):
    a, s = (v[k] for k in BOTH)
    for m in (a, s):
        require(
            m["net"] == sum(m["annual"].values()) == m["gross"] - m["fee"] - m["slip"]
            and m["trades"] == sum(m["counts"].values()),
            "TABLE_TOTALS",
        )
    return {
        "基础成交": a["trades"],
        "预算拦截": a["stages"].get("budget", 0),
        "基础毛额元": yuan(a["gross"]),
        "基础手续费元": yuan(a["fee"]),
        "基础滑点元": yuan(a["slip"]),
        "基础净额元": yuan(a["net"]),
        "基础日末回撤元": yuan(a["dd"]),
        "基础实亏超限": a["breach"],
        "加压成交": s["trades"],
        "加压手续费元": yuan(s["fee"]),
        "加压滑点元": yuan(s["slip"]),
        "加压净额元": yuan(s["net"]),
        "加压日末回撤元": yuan(s["dd"]),
        "加压实亏超限": s["breach"],
        "加压近两年成交": recent(s, "counts", YEARS),
        "加压近两年净额元": yuan(recent(s, "annual", YEARS)),
        "延后加压元": yuan(v["combined"]["net"]),
        "基础去三笔元": yuan(a["ex3"]),
        "加压去三笔元": yuan(s["ex3"]),
        "两档均正": int(min(a["net"], s["net"]) > 0),
        "两档去三笔均正": int(min(a["ex3"], s["ex3"]) > 0),
        **{f"{y}加压元": yuan(field(s, "annual", y)) for y in YEARS},
    }


def rule_table(accounts, r):
    explanations = {(q["代码"], q["账户"]): q for q in rows(ARCHIVE / "summary.csv")}
    for p in r.order:
        for k, tier in fixed(p):
            common = k in COMMON and tier == EQUAL
            if not common and p not in r.take:
                continue
            tag = identity(k, tier)
            q = accounts[p][tag]
            m = q["metrics"]
            detail = metrics(m)
            verdict = explanations[p, tag]
            require(
                verdict["净额元"] == detail["基础净额元"]
                and verdict["加压后元"] == detail["加压净额元"]
                and int(verdict["完整通过"]) == int(q["screen"]["full"]),
                "ORIGINAL_TABLE",
            )
            mark = r.marks[p][k] if common else None
            flags = dict.fromkeys(CRITERIA, "")
            if common:
                flags = dict(zip(CRITERIA, map(int, mark.tests), strict=True))
                require(all(flags[h] == detail[h] for h in ("两档均正", "两档去三笔均正")), "GATE_DIFFERENCE")
            flags.pop("两档均正")
            flags.pop("两档去三笔均正")
            family = next((FAMILY_NAME[f] for f, keys in FAMILIES.items() if k in keys), "专属")
            yield {
                "品种": NAMES[p],
                "代码": p,
                "账户": tag,
                "规则": RULES[p][k][0],
                "组别": family,
                "计入初筛": int(common),
                "单笔上限元": tier,
                "该品种初筛最高分": int(common and r.strongest(p) == k and r.scores[p] > 0),
                "原重点": int(PRIMARY.get(p, "X") == k and tier == TIERS[p]),
                "样本权重": f"{float(mark.fraction):.5f}" if common else "",
                "过门槛后分项数": mark.points if common else "",
                "单条分数": f"{float(mark.value):.4f}" if common else "",
                "两档同年盈利数": mark.positive_years if common else "",
                **flags,
                **detail,
                "加压去最好年再去三笔元": yuan(m["stress"]["after_both"]),
                "2023起重启加压元": yuan(q["recent"]["stress"]["net"]),
                "完整通过": int(q["screen"]["full"]),
                "原检查未过项": verdict["未通过原因"],
            }


def control_table():
    medium = read(PRIOR / "medium-accounts.json.gz")["accounts"]
    spread = read(PRIOR / "evaluation.json.gz")["products"]
    refs = {}
    for q in rows(PRIOR / "medium-rules.csv"):
        if q["预算元"] != str(EQUAL):
            continue
        p = q["代码"]
        kind = q["初始保护"]
        stop = {"前一小时": "hour", "日波幅": "wide"}[kind]
        key = f"{p}/{q['规则标识']}/{stop}/{EQUAL}"
        refs[p, key] = ("中期" + kind, q["规则"], medium[key], q)
    for q in rows(PRIOR / "summary.csv"):
        tag = q["检验编号"]
        if q["单笔上限元"] != str(EQUAL) or tag[0] not in "TQ":
            continue
        p = q["代码"]
        kind = {"T": "期限结构", "Q": "波动收缩"}[tag[0]]
        refs[p, tag] = (kind, q["规则"], spread[p]["scores"][tag], q)
    require(len(refs) == 280, "SECONDARY_SIZE")
    for (p, tag), (kind, name, record, src) in refs.items():
        m = metrics(record["metrics"])
        require((m["基础净额元"], m["加压净额元"]) == (src["净额元"], src["加压净额元"]), "CROSSCHECK_AMOUNT")
        require(m["基础成交"] == int(src["成交" if kind.startswith("中期") else "笔数"]), "CROSSCHECK_TRADES")
        yield {
            "品种": NAMES[p],
            "代码": p,
            "类别": kind,
            "原账户": tag,
            "规则": name,
            "单笔上限元": EQUAL,
            **m,
            "原经济条件通过": int(record["gate"]["economic"]),
            "原扩大校正通过": int(record["gate"]["strong"]),
            "未过项标识": " ".join(record["gate"]["failed"]),
        }


def summary(r, details, controls):
    omit = [v for v in rows(ROOT / "sensitivity.csv") if v["对照"] in {f"去掉{y}" for y in YEARS}]
    decisions = [frozen(y) for y in YEARS[2:]]
    tests = list(rows(ROOT / "annual-leaders.csv"))
    require(len(omit) == len(YEARS) and len(tests) == 40, "SCOPES")
    for i, p in enumerate(r.order, 1):
        name = NAMES[p]
        rules = [v for v in details if v["代码"] == p and v["计入初筛"]]
        prior = [v for v in controls if v["代码"] == p]
        positive = [v for v in prior if v["两档均正"]]
        next_year = [v for v in tests if v["代码"] == p and int(v["当年入选五种"])]
        count = sum(p in d["selected"] for d in decisions)
        require(
            Counter(v["类别"] for v in prior) == GROUPS and len(rules) == len(COMMON) and len(next_year) == count,
            "MARKET_PANEL",
        )
        yield {
            "名次": i,
            "品种": name,
            "代码": p,
            "重点研究": int(p in r.take),
            "研究分": f"{float(r.scores[p]):.4f}",
            "六条两档均正": sum(v["两档均正"] for v in rules),
            "其中去三笔仍均正": sum(v["两档去三笔均正"] for v in rules),
            "全部六项完整通过数": sum(v["完整通过"] for v in rules),
            "逐次去一年前五次数": sum(int(v[name + "名次"]) <= 5 for v in omit),
            "四次年初入选": count,
            "当年入选规则加压盈利年数": sum(Decimal(v["加压净额元"]) > 0 for v in next_year),
            "仅入选年度各自重启加压合计元": f"{sum(Decimal(v['加压净额元']) for v in next_year):.2f}" if count else "",
            "单条得分最高": RULES[p][r.strongest(p)][0] if r.scores[p] > 0 else "",
            **{kind + "两档正": sum(v["类别"] == kind for v in positive) for kind in GROUPS},
            "另28项两档正": len(positive),
            "另28项两档去三笔仍正": sum(v["两档去三笔均正"] for v in prior),
            "另28项原扩大校正通过": sum(v["原扩大校正通过"] for v in prior),
        }


def compare():
    a = list(rows(ROOT / "annual-pools.csv"))
    b = list(rows(ROOT / "annual-benchmark.csv"))
    require(len(a) == 192 and len(b) == 48, "POOL_COUNT")
    for case in COSTS.values():
        table = {(int(v["阶段"]), v["规则"], v["范围"]): Decimal(v["净额元"]) for v in a if v["成本"] == case}
        for k in (*COMMON, "全部"):
            block = [v for v in b if v["成本"] == case and k in ("全部", v["规则"])]
            keys = [(int(v["年份"]), v["规则"]) for v in block]
            vals = [table[y, key, SCOPES[0]] for y, key in keys]
            require(
                len(keys) == len(set(keys))
                and all(n == Decimal(v["入选净额元"]) for n, v in zip(vals, block, strict=True)),
                "NET_MATCH",
            )
            yield {
                "成本": case,
                "规则": k,
                "比较数": len(block),
                "入选五种盈利次数": sum(v > 0 for v in vals),
                "入选五种单组净额中位元": f"{median(vals):.3f}",
                "超过252组合中位次数": sum(int(v["高于中位"]) for v in block),
                "252组合名次中位": median(int(v["名次"]) for v in block),
                **{
                    "高于" + s + "次数": sum(table[y, key, SCOPES[0]] > table[y, key, s] for y, key in keys)
                    for s in SCOPES[1:]
                },
            }


def run(check):
    products = archived()
    r = rank(grid_from(products))
    require(tuple(PLAN["observed"]) == r.take, "UNCHANGED_LIST")
    rules = list(rule_table(products, r))
    controls = list(control_table())
    markets = list(summary(r, rules, controls))
    for name, table in (("screen", markets), ("rules", rules), ("cross-checks", controls), ("comparison", compare())):
        publish(ROOT / (name + ".csv"), csv_bytes(table), check)
    print("Ranking", label(r.take))
    print("Rules", len(rules), "including", sum(q["计入初筛"] for q in rules), "matched")
    print("Cross-checks", len(controls), "strong", sum(v["原扩大校正通过"] for v in controls))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
