"""A decision filter with no access to a trade result or current daily return."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import sqrt
from statistics import median

from spread_source import HERE, PRODUCTS, NAMES, YEARS, DAYS, INDEX, market, prior, read, require
from spread_signals import PEERS, DESIGN
from spread_stability import file_buffer
from spread_labels import amount
from medium_source import outpath
from swing_paths import HOLDS

PLAN = read(HERE / "confirmation.json")
require(PLAN["task"] == "ARCH-008" and HOLDS["wave"][1] == 125, "PRIOR_RISK_UNITS")
DECISION = "保留"
REASONS = ("缺前置数据", "两腿风险失衡", "抵消不足", "月差风险不低", "日周未同向", DECISION)
HORIZON = 60


@dataclass(frozen=True)
class Prior:
    risk: dict
    returns: dict


@dataclass(frozen=True)
class Check:
    reason: str
    a: int | None = None
    b: int | None = None
    corr: float | None = None


def inputs():
    risk = {p: [None] * len(DAYS) for p in PRODUCTS}
    returns = {p: [None] * len(DAYS) for p in PRODUCTS}
    for p in PRODUCTS:
        rows = read(market.SWING / "tapes" / (p + ".json.gz"))
        require([v[0] for v in rows] == list(prior.dates()[1][p]), "PRIOR_SESSIONS")
        for d, s, _, checks, _ in rows:
            require(prior.lots(p, d)[0] == s, "WAVE_DELIVERY")
            if checks:
                proxy = checks["wave"][0]
                require(type(proxy) is int and proxy > 0, "WAVE_RISK")
                risk[p][INDEX[d]] = proxy
    for y in YEARS:
        require(outpath(y).is_file(), "ARCHIVED_RETURNS")
        year = read(outpath(y))
        require(year["year"] == y, "RETURN_YEAR")
        for p in PRODUCTS:
            for d, s, step, _, _ in year["series"][p]:
                i = INDEX[d]
                require(prior.lots(p, d)[0] == s and int(d[:4]) == y, "DAILY_RETURN")
                require(type(step) is int or d == next(iter(prior.dates()[1][p])), "RETURN_CASH")
                returns[p][i] = step
    return Prior(risk, returns)


def hedge(a, b, left, right):
    if not a or not b or len(left) != HORIZON or len(right) != HORIZON or None in left or None in right:
        return Check(REASONS[0], a, b)
    # n times centered sums. Test the strict correlation inequality in integer arithmetic.
    x = HORIZON * sum(q * q for q in left) - sum(left) ** 2
    y = HORIZON * sum(q * q for q in right) - sum(right) ** 2
    z = HORIZON * sum(v * w for v, w in zip(left, right, strict=True)) - sum(left) * sum(right)
    require(x >= 0 and y >= 0 and z * z <= x * y, "CORRELATION_RANGE")
    corr = round(z / sqrt(x * y), 8) if x * y else None
    if max(a, b) > 2 * min(a, b):
        return Check(REASONS[1], a, b, corr)
    ok = z > 0 and (2 * a * z) ** 2 > b * b * x * y
    return Check(DECISION if ok else REASONS[2], a, b, corr)


def eligible(tape, i, p, key, side, risk, d20, weekly):
    """Receive scalar features only. Never read a candidate's possible fills."""
    require(side in (-1, 1) and key in DESIGN and risk > 0, "OPPORTUNITY")
    kind = DESIGN[key][1]
    if kind in ("single", "single_curve"):
        return Check(DECISION if d20 * side > 0 and weekly * side > 0 else REASONS[4])
    a = tape.risk[p][i]
    if kind == "curve":
        return Check(DECISION if a and risk < a else REASONS[3] if a else REASONS[0], a)
    require(kind == "pair" and i >= HORIZON, "PAIR_WARMUP")
    peer = PEERS[p][0]
    return hedge(a, tape.risk[peer][i], tape.returns[p][i - HORIZON : i], tape.returns[peer][i - HORIZON : i])


def confirm(archive, tape):
    report, w = file_buffer(
        "品种 代码 交易日 编号 主腿方向 已知计划风险元 首腿参照风险元 第二腿参照风险元 前60日相关 日线同向 完整周同向 处理"
    )
    filtered = []
    outcome = {}
    count = Counter()
    for i, row in enumerate(archive):
        require(row["day"] == DAYS[i], "INPUT_DATE")
        markets = {}
        for p, m in row["markets"].items():
            signals = {}
            d20, weekly = m["facts"]["d20"], m["facts"]["weekly"]
            for key, e in m["signals"].items():
                side = e["side"]
                r = eligible(tape, i, p, key, side, e["risk"], d20, weekly)
                if r.reason == DECISION:
                    signals[key] = e
                outcome[p, key, i] = r
                count[r.reason] += 1
                w.writerow(
                    [
                        NAMES[p],
                        p,
                        DAYS[i],
                        key,
                        side,
                        amount(e["risk"]),
                        amount(r.a),
                        amount(r.b),
                        r.corr,
                        int(side * d20 > 0),
                        int(side * weekly > 0),
                        r.reason,
                    ]
                )
            markets[p] = {**m, "signals": signals}
        filtered.append(dict(day=DAYS[i], markets=markets))
    require(len(outcome) == sum(count.values()) == 14607 and len(filtered) == len(DAYS), "SIGNAL_CENSUS")
    sheet, writer = file_buffer("主腿 参照 组别 总信号 " + " ".join(REASONS) + " 两腿较大与较小风险比中位 相关中位")
    for p in PRODUCTS:
        for family in ("P", "T", "Q"):
            group = [r for (product, tag, i), r in outcome.items() if p == product and tag[0] == family]
            recent = Counter(r.reason for r in group)
            ratios = [max(r.a, r.b) / min(r.a, r.b) for r in group if r.a and r.b]
            corr = [r.corr for r in group if r.corr is not None]
            writer.writerow(
                [
                    NAMES[p],
                    NAMES[PEERS[p][0]] if family == "P" else "",
                    family,
                    len(group),
                    *[recent[v] for v in REASONS],
                    round(median(ratios), 4) if ratios else "",
                    round(median(corr), 4) if corr else "",
                ]
            )
    return filtered, outcome, count, {"confirmation-signals": report, "confirmation-counts": sheet}
