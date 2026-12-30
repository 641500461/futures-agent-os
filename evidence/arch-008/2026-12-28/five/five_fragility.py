"""Ex post falsification. Miss a signal day, not a chosen winning fill. Rebuild all later competition."""

from __future__ import annotations
import argparse
from fractions import Fraction

from five_rules import PRODUCTS, PRIORITY, PP, TIERS, NAMES, YEARS, HERE, RUNTIME, read, publish, require, src
from five_book import POOL, policy, panel, verified_history, accounts, operate, identity, measure
from five_train import frozen
from five_eval import RESULT, BOTH, difference
from five_labels import amount, content, MARKETS, CASES, EXITED
from swing_book import stamp

PLAN = read(HERE / "fragility-plan.json")
OUTPUT = HERE / "fragility.json.gz"


def proposals(x, q, first):
    adaptive = set(q) == set(YEARS[2:])
    return [
        d
        for i, d in enumerate(x.days)
        if int(d[:4]) >= first
        and any(k in (x.signals[p][i] or {}) for p, (k, _) in (q[int(d[:4])] if adaptive else q).items())
    ]


def offsets(eligible):
    test = [eligible[i::10] for i in range(10)]
    require(sorted(d for dates in test for d in dates) == eligible and len(set(eligible)) == len(eligible), "OFFSETS")
    return test


def lost(b):
    # The single largest positive fill per year. First day wins a tie.
    pick = {}
    for t in b.orders:
        d = b.days[t.begin]
        if t.priced.net > pick.get(d[:4], ("", 0))[1]:
            pick[d[:4]] = (d, t.priced.net)
    return dict(pick.values())


def room(b):
    m = b.metric
    if not min(m["counts"].values()):
        return None
    y = min(m["counts"], key=lambda y: (Fraction(m["annual"][y], m["counts"][y]), y))
    return dict(year=y, amount=m["annual"][y], count=m["counts"][y])


def attempt(x, q, c, first, dates):
    forbid = frozenset((d, p) for d in dates for p in PRODUCTS)
    b = operate(x, q, c, first=first, exclude=forbid)
    require(not any(b.days[t.begin] in dates for t in b.orders), "EXIT_ONLY")
    m = b.metric
    return {k: m[k] for k in ("trades", "net", "breach", "dd", "annual", "ex3")}


def summary(x, q, c, b, first, dates):
    a = lost(b)
    remove = attempt(x, q, c, first, a)
    skipped = [attempt(x, q, c, first, k) for k in offsets(dates)]
    return dict(
        days=len(dates),
        trials=skipped,
        positive=sum(r["net"] > 0 for r in skipped),
        low=min(r["net"] for r in skipped),
        high=max(r["net"] for r in skipped),
        breaches=sum(r["breach"] > 0 for r in skipped),
        annual_positive=sum(min(r["annual"].values()) > 0 for r in skipped),
        every_year=dict(removed=a, direct=b.metric["net"] - sum(a.values()), new=remove),
        cushion=room(b),
    )


def pooled(x, q, c, b, first, p):
    trimmed = (
        {y: {m: v for m, v in items.items() if m != p} for y, items in q.items()}
        if set(q) == set(YEARS[2:])
        else {m: v for m, v in q.items() if m != p}
    )
    other = operate(x, trimmed, c, first=first)
    require(all(p not in t.products for t in other.orders), "REMOVE_INSTRUMENT")
    selected = [t.priced.net for t in b.orders if p in t.products]
    return dict(
        net=b.metric["net"],
        count=len(selected),
        contribution=sum(selected),
        residual=b.metric["net"] - sum(selected),
        other=other.metric["net"],
        change=other.cash - b.cash,
        other_dd=other.metric["dd"],
        other_over=other.metric["breach"],
    )


def risk_audit(x, p, tag, q, ref):
    out = []
    for c, lag in [(c, None) for c in (*BOTH, "delay", "combined")] + [(c, n) for c in BOTH for n in (5, 10)]:
        b = operate(x, q, c, timing="plus" + str(lag) if lag else None)
        if not lag:
            require(b.metric["breach"] == ref["metrics"][c]["breach"], "ORIGINAL_OVERRUN")
        count = 0
        for t in b.orders:
            if t.priced.net >= -t.cap:
                continue
            count += 1
            out.append(
                {
                    "品种": NAMES[p],
                    "账户": tag,
                    "成本和时序": CASES[c],
                    "另加分钟": lag or 0,
                    "入场": stamp(t.leg.start),
                    "离场": stamp(t.leg.end),
                    "合约": t.months[0],
                    "退出": EXITED[t.leg.reason],
                    "开盘越过止损": int(bool(t.leg.gap)),
                    "计划风险元": amount(t.risk),
                    "风险预算元": amount(t.cap),
                    "净额元": amount(t.priced.net),
                    "多亏元": amount(-t.cap - t.priced.net),
                }
            )
        require(count == b.metric["breach"], "CAP_EVENTS")
    return out


def pt_effects(x, vals, picks):
    rows = []
    for c in BOTH:
        for t, k in ((TIERS[PP], "B2"), (5000, "B2"), (TIERS[PP], "PT")):
            left = identity(k, t)
            right = identity("PT", t if k == "B2" else 5000)
            orig, after = (operate(x, policy(PP, tag, picks), c) for tag in (left, right))
            values, _ = difference(orig, after)
            if k == "B2" and t == TIERS[PP]:
                require(values["delta"] == vals["contrasts"][PP]["B2_PT"][c]["delta"], "PAIRED_PT")
            for d, what, before, new in values["effects"]:
                rows.append(
                    {
                        "成本": CASES[c],
                        "原账户": left,
                        "对照账户": right,
                        "日期": d,
                        "变化": {
                            "retimed": "改时间",
                            "opposite": "改方向",
                            "repriced": "改退出或金额",
                            "lost": "不再成交",
                            "added": "新成交",
                        }[what],
                        "原净额元": amount(before),
                        "新净额元": amount(new),
                        "增量元": amount(new - before),
                    }
                )
    return rows


def run(check=False, preview=False):
    require(PLAN["purpose"].startswith("Adverse checks"), "SCOPE")
    x = panel(verified_history())
    picks = frozen()
    data = read(RESULT)
    pace = src.Pacer()
    shocks = {}
    pools = []
    breach = []
    table = []
    for p, k in accounts():
        q = policy(p, k, picks)
        r = data["accounts"][p][k]
        if p in PRIORITY:
            breach.extend(risk_audit(x, p, k, q, r))
        for first in (2023,) if k == "rolling" else (2021, 2023):
            dates = proposals(x, q, first)
            for c in BOTH:
                b = operate(x, q, c, first=first)
                m = b.metric
                require(measure(b, True) == r["metrics" if first == 2021 else "recent"][c], "SOURCE_BOOK")
                label = {"研究组": MARKETS[p], "账户": k, "起点": first, "成本": CASES[c]}
                a = summary(x, q, c, b, first, dates)
                shocks.setdefault(p, {}).setdefault(k, {}).setdefault(str(first), {})[c] = a
                cushion = a["cushion"]
                table.append(
                    {
                        **label,
                        "信号日": len(dates),
                        "原成交": m["trades"],
                        "净额元": amount(m["net"]),
                        "十次中盈利": a["positive"],
                        "十次中逐年盈利": a["annual_positive"],
                        "十次中有超预算": a["breaches"],
                        "最小净额元": amount(a["low"]),
                        "最大净额元": amount(a["high"]),
                        "逐年去最大盈利后元": amount(a["every_year"]["direct"]),
                        "逐年漏掉最大盈利日重算元": amount(a["every_year"]["new"]["net"]),
                        "每笔空间最小年": cushion["year"] if cushion else "",
                        "当年每笔盈亏元": amount(cushion["amount"] / cushion["count"]) if cushion else "",
                    }
                )
                if p in POOL:
                    outcomes = {drop: pooled(x, q, c, b, first, drop) for drop in POOL[p]}
                    require(sum(v["contribution"] for v in outcomes.values()) == m["net"], "POOL_PNL")
                    for drop, v in outcomes.items():
                        pools.append(
                            {
                                **label,
                                "移除": NAMES[drop],
                                "原净额元": amount(v["net"]),
                                "该品种成交": v["count"],
                                "原贡献元": amount(v["contribution"]),
                                "直接扣除元": amount(v["residual"]),
                                "重新竞争后元": amount(v["other"]),
                                "重算净变化元": amount(v["change"]),
                                "重算回撤元": amount(v["other_dd"]),
                                "重算超限": v["other_over"],
                            }
                        )
                pace.pace()
    require(len(table) == 270 and len(pools) == 70, "ROBUSTNESS_CASES")
    output = RUNTIME / "extras" if preview else HERE
    publish(output / OUTPUT.name, shocks, check)
    for name, vals in [
        ("missed", table),
        ("without", pools),
        ("risk-events", breach),
        ("pt-change", pt_effects(x, data, picks)),
    ]:
        publish(output / (name + ".csv"), content(vals), check)
    print(
        "Missed days",
        len(table) * 10,
        "best by year",
        len(table),
        "market removals",
        len(pools),
        "risk cases",
        len(breach),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--preview", action="store_true")
    cfg = ap.parse_args()
    run(cfg.check, cfg.preview)
