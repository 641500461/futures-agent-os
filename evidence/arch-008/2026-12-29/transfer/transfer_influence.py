"""Post-result stresses. No new signals or decision permissions."""

from __future__ import annotations
from collections import Counter
import argparse
from transfer_rules import (
    HERE,
    STARTS,
    TIMES,
    BOTH,
    CU,
    HOG,
    PAIRS,
    SPECS,
    PARENTS,
    COPPER,
    DAYS,
    with_copper,
    read,
    publish,
    require,
    build,
    src,
)
from transfer_eval import CASH, PAIR
from transfer_audit import BRIDGE, AUDIT
from protect_missed import mask
from protect_book import operate, summary
from protect_labels import content, amount as money, CASES
from protect_eval import healthy

OUTPUT = HERE / "influence.json.gz"
SHOCKS = tuple(read(HERE / "challenges.json")["stress_dates"])
DATES = (*SHOCKS, "both")
BLOCKS = (2021, 2023, 2025)
TESTS = ("base", *TIMES)


def pairs_tails(bridge, z):
    """Net at entry-day level to avoid counting both a displaced contract and its replacement as independent."""
    net = Counter()
    years = Counter()
    for t in bridge["rows"]:
        net[t["day"]] += t["delta"]
        years[t["day"][:4]] += t["delta"]
    require(sum(net.values()) == z["delta"] and all(years[k] == v for k, v in z["annual"].items()), "YEAR_SUM")
    ranking = sorted((d for d, v in net.items() if v > 0), key=lambda d: (-net[d], d))
    require(z["ex3"] == z["delta"] - sum(net[d] for d in ranking[:3]), "ORIGINAL_DELETION")
    best = min((k for k, v in years.items() if v > 0), key=lambda k: (-years[k], k), default=None)
    other = [d for d in ranking if d[:4] != best][:3]
    blocks = {str(y): sum(years[str(i)] for i in (y, y + 1)) for y in BLOCKS if str(y) in z["annual"]}
    tail = z["delta"] - years[best]
    require(sum(blocks.values()) == z["delta"] and tail == z["after_year"], "SEGMENTS")
    return dict(
        blocks=blocks,
        all_up=min(blocks.values()) > 0,
        best=best,
        drop={d: net[d] for d in other},
        after=tail - sum(net[d] for d in other),
        top=ranking[0] if ranking else None,
        maximum=net[ranking[0]] if ranking else 0,
        net=z["delta"],
    )


def exclusions(x, y, c, ledger, pace):
    """Remove CU admissions before allocation. All later entries compete subject to the original policy."""
    charts = {d: mask(x, {CU: {DAYS.index(z) for z in (SHOCKS if d == "both" else [d])}}) for d in DATES}
    out = {}
    for parent in PARENTS:
        base = ledger[parent][c]["net"]
        for k in COPPER:
            name = with_copper(parent, k)
            original = ledger[name][c]["net"]
            outcomes = out[name] = dict(parent=parent, key=k, original=original - base)
            for d, s in charts.items():
                if c not in BOTH and d != "both":
                    continue
                b = operate(s, SPECS[name], c, first=y)
                require(
                    all(b.days[t.begin] not in (SHOCKS if d == "both" else [d]) for t in b.orders if CU in t.products),
                    "EXCLUSION",
                )
                g = summary(b, True)
                outcomes[d] = dict(
                    delta=g["net"] - base,
                    change=g["net"] - original,
                    dd=g["dd"],
                    clean=healthy(g),
                    tail=g["after_both"],
                )
            pace.pace()
    return out


def evaluate(check=False):
    x, _ = build()
    pace = src.Pacer()
    cash = read(CASH)
    comparisons = read(PAIR)
    bridges = read(BRIDGE)
    audit = read(AUDIT)
    data = {}
    tails = []
    gaps = []
    pig = []
    for y in STARTS:
        year = str(y)
        ledger = cash[year]["scores"]
        info = data[year] = {"segments": {}, "exclusions": {}}
        for c in TESTS:
            labels = {"起点": y, "成本": CASES[c]}
            if c in BOTH:
                impacts = info["segments"][c] = {}
                for t, a, b in PAIRS:
                    key = a + ">" + b
                    z = comparisons[year][key][c]
                    v = impacts[key] = pairs_tails(bridges[year][c][key], z)
                    tails.append(
                        {
                            **labels,
                            "问题": t,
                            "原账户": a,
                            "新账户": b,
                            "增量元": money(v["net"]),
                            **{str(k) + "至" + str(k + 1) + "元": money(v["blocks"].get(str(k))) for k in BLOCKS},
                            "各段均正": v["all_up"],
                            "最佳增量年": v["best"],
                            "另去开仓日": " ".join(v["drop"]),
                            "剔除后元": money(v["after"]),
                            "最佳入场日": v["top"],
                            "最大单日增量元": money(v["maximum"]),
                        }
                    )
                for n, v in audit[year][c].items():
                    if "hog" not in v:
                        continue
                    z = v["hog"]
                    h = v["without"][HOG]
                    m = v["help"]["months"]
                    pig.append(
                        {
                            **labels,
                            "账户": n,
                            "原净额元": money(ledger[n][c]["net"]),
                            "生猪贡献元": money(z["total"]),
                            "生猪正月份贡献元": money(z["positive"]),
                            "所有生猪盈利月贡献归零后元": money(z["remaining"]),
                            "静态剔除生猪后元": money(z["inactive"]),
                            "去生猪重算元": money(h["net"]),
                            "释放仓位等变化元": money(h["substitution"]),
                            "生猪实际增益元": money(h["actual"]),
                            "生猪亏损月": m["loss"],
                            "棉花盈利月": m["help"],
                            "棉花足额抵补月": m["fully"],
                            "棉花同期净额元": money(m["change"]),
                        }
                    )
            outcomes = info["exclusions"][c] = exclusions(x, y, c, ledger, pace)
            for n, v in outcomes.items():
                for d in DATES:
                    if d not in v:
                        continue
                    ref = v[d]
                    gaps.append(
                        {
                            **labels,
                            "无铜账户": v["parent"],
                            "加铜账户": n,
                            "入场前禁用沪铜日期": " ".join(SHOCKS) if d == "both" else d,
                            "原增量元": money(v["original"]),
                            "禁用后增量元": money(ref["delta"]),
                            "变化元": money(ref["change"]),
                            "禁用后回撤元": money(ref["dd"]),
                            "禁用后剔除最佳年及其余三笔元": money(ref["tail"]),
                            "未超限": ref["clean"],
                        }
                    )
        print("Exclusions", year, len(gaps), "paired tails", len(tails), "hog observations", len(pig), flush=True)
    publish(OUTPUT, data, check)
    publish(HERE / "exclusions.csv", content(gaps), check)
    publish(HERE / "segments.csv", content(tails), check)
    publish(HERE / "hog.csv", content(pig), check)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    evaluate(p.parse_args().check)
