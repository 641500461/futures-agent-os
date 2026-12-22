"""Descriptive timing diagnostic. Rotated tapes are noncausal controls, never proposals."""

from __future__ import annotations

import argparse
from itertools import groupby
from random import Random
from statistics import median_low
import json

from intervals import CROSS
from pack import read_package, unpack
from replay import replay, ledger
from reporting import TITLES, NAMES, table, money
from screening import metrics, read, report_path
from signals import BOOK
from sources import HERE, PRODUCTS, Pacer, require

DRAWS = 1000
STAGES = ("test", "seen")


def segments(panel, available, horizon):
    """Only rotate eligible decision points within each consecutive quarter and delivery contract."""
    rows = list(panel.items())
    limit = len(rows) - int(horizon in CROSS)

    def segment(i):
        d, r = rows[i]
        return d[:4], (int(d[5:7]) - 1) // 3, r["contract"]

    return [tuple(j for j in indices if available[j]) for _, indices in groupby(range(limit), segment)]


def shift(signs, parts, rng):
    out = list(signs)
    for indices in parts:
        n = len(indices)
        if n < 2:
            continue
        offset = rng.randrange(n)
        for k, j in enumerate(indices):
            out[j] = signs[indices[(k + offset) % n]]
    return tuple(out)


def measure(product, data, code, source, seed, draws=DRAWS, timer=None):
    panel, tape, eligibility = data
    rule = BOOK[code]
    signals = tuple(tape[code])
    groups = segments(panel, eligibility[rule.key], rule.horizon)
    all_days = [i for part in groups for i in part]
    limit = len(signals) - int(rule.horizon in CROSS)
    exposure = sum(abs(s) for s in signals[:limit])
    require(sum(abs(signals[i]) for i in all_days) == exposure, "BAD_TIMING_MASK")
    original = ledger(replay(product, rule.horizon, panel, signals)).metrics
    require(original == source, "TIMING_BASE_MISMATCH")
    r = dict(
        seed=seed,
        signals=exposure,
        original=original["net"],
        trades=original["trades"],
        intervals=original["intervals"],
        days=len(all_days),
        groups=sum(bool(g) for g in groups),
        movable=sum(len(set(signals[i] for i in g)) > 1 for g in groups),
        draws=draws,
        interrupted=0,
        different_exposure=0,
        unchanged=0,
    )
    if not original["valid"]:
        return dict(r, valid=False)
    rng = Random(seed)
    amounts = []
    quantities = []
    for k in range(draws):
        signs = shift(signals, groups, rng)
        r["unchanged"] += int(signs == signals)
        a = ledger(replay(product, rule.horizon, panel, signs)).metrics
        if not a["valid"]:
            r["interrupted"] += 1
        else:
            r["different_exposure"] += int(a["intervals"] != original["intervals"])
            amounts.append(a["net"])
            quantities.append(a["trades"])
        if timer and (k + 1) % 100 == 0:
            timer.pace()
    if r["interrupted"] or r["different_exposure"] or not r["movable"]:
        return dict(r, valid=False)
    amounts.sort()
    return dict(
        r,
        valid=True,
        median=median_low(amounts),
        low=amounts[(draws - 1) // 10],
        high=amounts[(9 * draws - 1) // 10],
        median_trades=median_low(quantities),
        strict=sum(n < original["net"] for n in amounts),
        ties=amounts.count(original["net"]),
    )


def compute(timer):
    out = {}
    frozen = read(report_path("check"))["items"]
    for i, s in enumerate(STAGES):
        receipts = read_package(s)["receipts"]
        info = metrics(s)
        rows = {}
        for j, p in enumerate(PRODUCTS):
            c = frozen[p]["choice"]
            require(receipts[p]["signals"] == [c], "TIMING_POLICY_CHANGED")
            rows[p] = dict(
                code=c, **measure(p, unpack(p, receipts[p]), c, info[p][c]["base"], 20261222 + 100 * i + j, timer=timer)
            )
        out[s] = rows
    return out


def document(result):
    lines = [
        "# 同样的多空信号次数，换个日期会怎样",
        "**这是读完留出结果后增加的解释性对照。** 它不能通过、淘汰或替换任何规则。"
        "第一轮[留出判定](report.md)和先前约定的[共用趋势对照](audit.md)保持原样。"
        "持续做多和做空往往有更多持仓机会。这里追问的是，在同一季和同一交割月内，同样多的方向信号放在别的日期，结果通常怎样。",
        f"按季度与连续使用的交割月分段，在具备决策资料的日期中，将整段多、空、空仓标记循环移位。"
        f"每段独立等概率选择偏移量，包括零。隔夜与跨日跳过最后一天。各对象各做 {DRAWS:,} 次，采用[固定种子](timing.json)。"
        "各段多、空和空仓次数保持不变。逐次重放相同止损、延迟、手续费、滑点及换月。"
        "出现路径中断、成功持有区间数不一致或所有分段都不能移动时，不比较净额分布。",
        "持有区间指一次日内、隔夜或跨日计算。续持、止损和新开会影响完整交易笔数，也会改变实际暴露的分钟数与成本。"
        "原规则胜出指原净额严格超过多少次移位，持平单列。分位和中位取升序中第 100、500、900 项。金额按一手人民币。",
    ]
    for stage in STAGES:
        rows = []
        for p in PRODUCTS:
            v = result[stage][p]
            values = (
                [
                    v["median_trades"],
                    money(v["low"]),
                    money(v["median"]),
                    money(v["high"]),
                    money(v["original"] - v["median"]),
                    v["strict"],
                    v["ties"],
                ]
                if v["valid"]
                else ["—"] * 7
            )
            rows.append([NAMES[p], v["signals"], v["trades"], money(v["original"]), *values])
        lines.extend(
            [
                "## " + TITLES[stage],
                table(
                    [
                        "品种",
                        "信号",
                        "原笔数",
                        "原净额",
                        "移位笔数中位",
                        "10% 分位",
                        "移位净额中位",
                        "90% 分位",
                        "原净额减中位",
                        "原规则胜出",
                        "持平",
                    ],
                    rows,
                ),
            ]
        )
    lines.extend(
        [
            "## 怎么读",
            "移位保留了原来的季度方向倾向。若对照也大多盈利，原净额可能有相当一部分来自这个阶段本身的价格方向。"
            "若原规则排得靠前而总额为负，实际亏损仍然存在。样本内的相对排位不会消除回撤和预算限制。",
            "对照重复使用同一段行情，信号可能被移至当时还不可知的日期，无法执行这些移位交易。"
            "各次移位可能重复，原信号的选定规则也在先前数据上筛过。这里的次数不能解读为显著性、胜率或未来盈利概率。",
        ]
    )
    return "\n\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    opt = ap.parse_args()
    result = compute(Pacer())
    for name, body in [
        ("timing.json", json.dumps(result, sort_keys=True, indent=2) + "\n"),
        ("timing.md", document(result)),
    ]:
        path = HERE / name
        if opt.check:
            require(path.read_text() == body, "TIMING_CHANGED")
        else:
            path.write_text(body)
    print(
        "replayed timing controls",
        sum(v["draws"] for x in result.values() for v in x.values() if v["original"] is not None),
    )


if __name__ == "__main__":
    main()
