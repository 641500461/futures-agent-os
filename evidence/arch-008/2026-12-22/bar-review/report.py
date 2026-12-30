"""Rebuild the local Chinese inspection report from the verified cohort, offline."""

import argparse
from decimal import Decimal, ROUND_HALF_UP
import gzip
import json

from screen import HERE, COSTS, verified_report, aggregate
from audit import check, read, check_path

NAMES = {
    "DCE.LH2701": "生猪",
    "DCE.I2701": "铁矿石",
    "CZCE.CF701": "棉花",
    "DCE.C2701": "玉米",
    "DCE.M2701": "豆粕",
    "DCE.PP2701": "聚丙烯",
    "DCE.Y2705": "豆油",
    "SHFE.AU2702": "黄金",
    "SHFE.CU2701": "沪铜",
    "SHFE.FU2701": "燃料油",
}
LABELS = {"PULLBACK_RESUME": "回调恢复", "RANGE_BREAKOUT": "区间突破"}
REASONS = {
    "DEVELOPMENT_NOT_QUALIFIED": "训练期未达标",
    "FIRST_FEWER_THAN_10": "前段不足 10 笔",
    "SECOND_FEWER_THAN_10": "后段不足 10 笔",
    "FIRST_NONPOSITIVE": "前段净额未转正",
    "SECOND_NONPOSITIVE": "后段净额未转正",
    "OPPOSITE_CONTROL": "未完整配对或未胜反向对照",
    "TWO_TICKS_NONPOSITIVE": "每边两跳净额未转正",
    "DELAY_240_NONPOSITIVE": "延迟 4 分钟净额未转正",
    "OBSERVATION_GAP": "持有期间有缺失或无成交的分钟",
    "LOSS_OVER_CAP": "有单笔损失超过预算",
    "BLOCK_LOWER_BOUND": "重采样日均下界未转正或不可计算",
}
for phase, name in (("DEV", "训练期"), ("FIRST", "前段"), ("SECOND", "后段")):
    for code, reason in (
        ("_COVERAGE", "覆盖率不足"),
        ("_SOURCE_CONTINUITY", "源序号或时间不连续"),
        ("_UNCLOSED", "路径未退出或已停止"),
    ):
        REASONS[phase + code] = name + reason


def fmt(value):
    if value is None:
        return "—"
    return format(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ",.2f").replace("-", "−")


def path_stats(path):
    return {k: v for k, v in path.items() if k != "daily"}


def trial_rows(rows, arm, delay, path):
    # One row per holdout trading date. None carries an already halted or
    # unclosed path. Never fill it with zero or resume later dates.
    ledger = []
    for source, daily in zip(rows, path["daily"], strict=True):
        trade = source["arms"][arm]["trials"][delay]["trade"]
        if daily is None:
            ledger.append(None)
        elif not trade:
            check(Decimal(daily) == 0, "NON_ZERO_NO_ENTRY")
            ledger.append(0)
        else:
            check(trade["status"] == "CLOSED" and trade["net"]["1"] == daily, "MISMATCHED_PATH")
            ledger.append(
                dict(
                    time=trade["time"][5:19].replace("T", " "),
                    direction=trade["direction"],
                    delay=trade["delay_minutes"],
                    exit_minute=trade["exit_minute"],
                    intrabar=trade["intrabar"],
                    ambiguous=trade["ambiguous"],
                    exit=trade["exit"],
                    net=trade["net"],
                    gap=trade["gap"],
                )
            )
    check(sum(bool(t) for t in ledger) == path["closed"], "MISSING_CLOSED_PATH")
    for k in ("0", "1", "2"):
        check(sum(Decimal(t["net"][k]) for t in ledger if t) == Decimal(path["net"][k]), "LEDGER_TOTAL")
    return ledger


def same_signal(fast, main):
    """Post-screen diagnostic. Same trading day alone is insufficient."""
    pairs = [
        (Decimal(a["net"]["1"]), Decimal(b["net"]["1"]))
        for a, b in zip(fast, main, strict=True)
        if a and b and a["time"] == b["time"] and a["direction"] == b["direction"]
    ]
    return dict(
        count=len(pairs),
        fast=str(sum(a for a, b in pairs)) if pairs else None,
        main=str(sum(b for a, b in pairs)) if pairs else None,
        better=sum(a > b for a, b in pairs),
        same=sum(a == b for a, b in pairs),
        worse=sum(a < b for a, b in pairs),
    )


def interrupted(path):
    return bool(path["unresolved"] or path["halted_dates"])


def net(path, stress="1"):
    return None if interrupted(path) or not path["closed"] else path["net"][stress]


def assemble(n, rows, selected, result, checks, retained, matched):
    arm = result["arm"]
    other, alt = next(iter(result["alternate"].items()))
    test = result["test"]
    misses = test["reasons"]
    high = misses.get("NO_TWO_FRAME_MAJORITY", 0)
    minute = misses.get("ONE_MINUTE_NOT_CONFIRMED", 0)
    pattern = sum(misses.get(code, 0) for code in ("NO_FIVE_MINUTE_BREAKOUT", "NO_FIVE_MINUTE_RESUMPTION"))
    economics = sum(
        misses.get(code, 0)
        for code in (
            "INVALID_PROTECTION_GEOMETRY",
            "STRUCTURAL_STOP_EXCEEDS_RISK_CAP",
            "TARGET_DOES_NOT_COVER_STRESSED_COSTS",
        )
    )
    check(test["ready"] == high + minute + pattern + economics + test["candidates"], "TRIGGER_ACCOUNTING")
    check(test["slots"] == sum(misses.values()) + test["candidates"], "SLOT_ACCOUNTING")
    check(
        all(
            misses.get(r, 0) == alt["reasons"].get(r, 0) for r in ("NO_TWO_FRAME_MAJORITY", "ONE_MINUTE_NOT_CONFIRMED")
        ),
        "SHARED_GATE_CHANGED",
    )
    paths = {}
    for delay, path in test["paths"].items():
        p = paths[delay] = dict(
            **path_stats(path),
            capped=checks["test_after_daily_cap"][delay],
            ledger=trial_rows(rows[65:], arm, delay, path),
        )
        p["interrupted"] = interrupted(path)
        p["not_scored"] = test["candidates"] - p["closed"] - p["unresolved"] - p["capped"] - sum(p["rejected"].values())
        check(p["not_scored"] >= 0 and (not p["not_scored"] or p["halted_dates"] > 0), "FUNNEL_MISMATCH")
    first_unresolved = next(
        (
            t["time"]
            for row in rows
            if (t := row["arms"][arm]["trials"]["180"]["trade"]) and t["status"] == "UNRESOLVED"
        ),
        None,
    )
    # Supplementary, never used in selection or eligibility. Reset the initial
    # position on the holdout boundary, then keep the original halt rule.
    fresh = aggregate(rows[65:], arm, 180)
    check_path(rows[65:], arm, "180", fresh)
    return dict(
        symbol=n,
        name=NAMES[n],
        strategy=LABELS[arm],
        status="待独立复核" if not result["reasons"] else "未通过",
        eligible=selected["eligible"],
        reasons=[REASONS[k] for k in result["reasons"]],
        training=path_stats(selected["scores"][arm]),
        first=path_stats(result["first"]["paths"]["180"]),
        second=path_stats(result["second"]["paths"]["180"]),
        paths=paths,
        lower=result["lower_mean_cny"],
        same_signal=same_signal(paths["60"]["ledger"], paths["180"]["ledger"]),
        fresh=path_stats(fresh),
        first_unresolved=first_unresolved,
        slots=test["slots"],
        ready=test["ready"],
        votes=high,
        minute=minute,
        pattern=pattern,
        cost_misses=economics,
        candidates=test["candidates"],
        directions=test["directions"],
        minutes=checks["raw_count"],
        missing_phases=len(checks["no_phase_minutes"]),
        retained=retained,
        cohort=matched["cohort"],
        cross=matched["old_at_timely_hits"],
        alternate=dict(
            strategy=LABELS[other],
            candidates=alt["candidates"],
            training=path_stats(selected["scores"][other]),
            test=path_stats(alt["paths"]["180"]),
        ),
        economics=COSTS[n]["parameters"],
    )


def collect(results=None):
    if results is None:
        results = verified_report()
    rows = json.loads(gzip.decompress((HERE / "derived.json.gz").read_bytes()))["rows"]
    selection = read("selection.json")["instruments"]
    retained = read("retained.json")
    checks = read("audit-summary.json")
    matched = read("repeat.json")["instruments"]
    check(
        set(NAMES) == set(selection) == set(checks) == set(retained["instruments"]) == set(matched), "MISSING_CONTRACT"
    )
    series = [
        assemble(n, rows[n], selection[n], results["instruments"][n], checks[n], retained["instruments"][n], matched[n])
        for n in NAMES
    ]
    return dict(
        dates=sum(results["calendar"][1:], []),
        series=series,
        train_eligible=sum(x["eligible"] for x in series),
        passed=sum(not x["reasons"] for x in series),
        minutes=sum(x["minutes"] for x in series),
        inputs=retained["inputs"],
    )


def markdown(data):
    series = data["series"]
    dates = [d[5:].replace("-", "/") for d in data["dates"]]

    def pair(path):
        return "中断" if interrupted(path) else str(path["closed"]) + " / " + fmt(net(path))

    def total(key):
        return sum(x[key] for x in series)

    def paths(delay="180"):
        return [x["paths"][delay] for x in series if not interrupted(x["paths"][delay])]

    def pos(k="1", delay="180"):
        return sum(p["closed"] > 0 and Decimal(p["net"][k]) > 0 for p in paths(delay))

    def matched(k):
        return sum(x["cohort"].get(k, 0) for x in series)

    def cross(k):
        return sum(x["cross"].get(k, 0) for x in series)

    def combine(key):
        return sum(x["paths"]["180"][key] for x in series)

    def rejected(code):
        return sum(x["paths"]["180"]["rejected"].get(code, 0) for x in series)

    def exit_count(code):
        return sum(x["paths"]["180"]["exits"].get(code, 0) for x in series)

    lines = [
        "# 十合约多周期 K 线验证",
        "",
        f"**{data['passed']}/10 个合约通过历史筛选，独立放行 0 个。** 训练期达标 {data['train_eligible']} 个。主情景下 {len(paths())} 个合约完成样本外检验，其中 {pos()} 个净额为正。各合约独立计数，未合并账户收益。现行模拟配置未切换。",
        "",
        "历史回放仅订阅 1 分钟和日 K。分时段合成 5、15 分钟线，按交易日合成上一完整交易周。周、日、15 分钟至少两者同向，5 分钟判断回调恢复或区间突破，1 分钟确认。所有信号只使用已收盘的 K 线。",
        "",
        f"2026 年 7 月 1 日至 12 月 21 日，十合约共 {data['minutes']:,} 根分钟线，含观察时段以外部分。按 65 天训练、27 天检验前段、26 天检验后段固定切分。主情景为信号后 3 分钟开盘价，开平各计一跳价格摩擦并扣费。每合约每交易日最多开一次，一手。",
        "",
        "## 各合约的样本外表现",
        "",
        "表中为完整阶段的模拟平仓笔数和净额，单位元。中断表示某笔到期没有可用价格，此后该路径停止，不能填零。训练期都不达标时，按原方案保留一条作诊断，不构成推荐。",
        "",
        f"|品种与合约|训练选定|训练期|{dates[0]}–{dates[26]}|{dates[27]}–{dates[-1]}|样本外合计|历史筛选|",
        "|---|---|---:|---:|---:|---:|---|",
    ]
    for v in series:
        p = v["paths"]["180"]
        lines.append(
            f"|{v['name']} {v['symbol']}|{v['strategy']}|{pair(v['training'])}|{pair(v['first'])}|{pair(v['second'])}|{pair(p)}|{v['status']}|"
        )
    lines += [
        "",
        "## 触发前卡在哪里",
        "",
        f"{total('slots'):,} 个观察点，{total('ready'):,} 个具备评估条件。以下按第一处不满足的条件计数，避免把多个失败原因重复相加。方向票来自上一完整交易周、前一交易日和最近收盘的 15 分钟 K 线。十字线弃权。",
        "",
        "|合约|可评估 / 观察点|方向不足两票|1 分钟未确认|5 分钟形态不符|保护或成本不符|多头 / 空头触发|",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for v in series:
        lines.append(
            f"|{v['name']}|{v['ready']} / {v['slots']}|{v['votes']}|{v['minute']}|{v['pattern']}|{v['cost_misses']}|{v['directions'].get('LONG', 0)} / {v['directions'].get('SHORT', 0)}|"
        )
    lines += [
        "",
        "## 触发后的去向",
        "",
        f"共 {total('candidates'):,} 次触发。因路径已中断跳过 {combine('not_scored')} 次，因当日已开仓跳过 {combine('capped')} 次。入场前先碰止损 {rejected('STOP_BEFORE_ENTRY')} 次、先到目标 {rejected('TARGET_BEFORE_ENTRY')} 次，开盘越出入场带 {rejected('ENTRY_BAND')} 次，缺 K 线或开盘无成交 {rejected('MISSING_WAIT_BAR') + rejected('MISSING_ENTRY_BAR')} 次。另有 {combine('unresolved')} 笔到期未退出。",
        "",
        f"实际计入的假设路径闭合 {combine('closed')} 笔，其中盈利 {combine('win')} 笔。止损 {exit_count('STOP')} 笔、目标 {exit_count('TARGET')} 笔、到时退出 {exit_count('TIME')} 笔。同一分钟内止损和目标都被触及且开盘不能判定顺序的有 {combine('ambiguous')} 笔，按先止损处理。",
        "",
        "|合约|触发|中断后 / 同日上限|先到止损 / 目标|越出入场带|无数据|闭合 / 盈利|止损 / 目标 / 到时|",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for v in series:
        p = v["paths"]["180"]
        r, e = p["rejected"], p["exits"]
        lines.append(
            f"|{v['name']}|{v['candidates']}|{p['not_scored']} / {p['capped']}|{r.get('STOP_BEFORE_ENTRY', 0)} / {r.get('TARGET_BEFORE_ENTRY', 0)}|{r.get('ENTRY_BAND', 0)}|{r.get('MISSING_WAIT_BAR', 0) + r.get('MISSING_ENTRY_BAR', 0)}|{p['closed']} / {p['win']}|{e.get('STOP', 0)} / {e.get('TARGET', 0)} / {e.get('TIME', 0)}|"
        )
    if any(v["first_unresolved"] for v in series):
        lines += [
            "",
            "### 补充诊断 · 样本外首日单独从空仓开始",
            "",
            "发现到期无成交价后补做。只改变样本外开始时的持仓状态，再遇中断仍停止。此结果没有用于选规则、替换主结果或放行。",
        ]
        for v in series:
            if v["first_unresolved"]:
                p = v["fresh"]
                lines += [
                    "",
                    f"{v['name']}首次不能按时退出的信号出现在北京时间 {v['first_unresolved'][:16].replace('T', ' ')}。独立重置后为 {pair(p)}，盈利 {p['win']} 笔。",
                ]
    lines += [
        "",
        "## 等待与成本敏感性",
        "",
        f"等待 1 分钟，{len(paths('60'))} 个合约路径完整，其中 {pos('1', '60')} 个为正。等待 4 分钟，{len(paths('240'))} 个完整，其中 {pos('1', '240')} 个为正。主情景把每边一跳降到零，仅计手续费，{pos('0')} 个为正。不同等待会改变可入场的样本。",
        "",
        "一跳是对每边价差及滑点的合并假设。零跳没有计入这些摩擦。反向对照同一开盘价、镜像止损和目标。日均下界是交易日净额按 5 日循环区块重采样 10,000 次的第 0.5 百分位。缺失值以横线标示。",
        "",
        "|合约|1 分钟一跳|3 分钟零跳|3 分钟一跳|3 分钟两跳|4 分钟一跳|反向一跳|最大回撤|日均下界|",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for v in series:
        p = v["paths"]["180"]
        vals = [
            net(v["paths"]["60"]),
            *(net(p, k) for k in ("0", "1", "2")),
            net(v["paths"]["240"]),
            p["opposite"] if net(p) is not None and p["matched"] == p["closed"] else None,
            p["drawdown_cny"] if net(p) is not None else None,
            v["lower"] if net(p) is not None else None,
        ]
        lines.append("|" + v["name"] + "|" + "|".join(map(fmt, vals)) + "|")
    lines += [
        "",
        "## 同一时刻的信号",
        "",
        f"同一合约、交易日、方向、信号分钟在等待 1 分钟和 3 分钟后均能闭合的有 {sum(x['same_signal']['count'] for x in series)} 组。两组均按每边一跳。该子集排除了过早失效的信号，仅供诊断。",
        "",
        "|合约|配对数|1 分钟净额|3 分钟净额|1 分钟较好 / 相同 / 较差|",
        "|---|---:|---:|---:|---:|",
    ]
    for v in series:
        c = v["same_signal"]
        lines.append(
            f"|{v['name']}|{c['count']}|{fmt(c['fast'])}|{fmt(c['main'])}|{c['better']} / {c['same']} / {c['worse']}|"
        )
    lines += [
        "",
        "## 未通过的条件与备选规则",
        "",
        "另一条规则只作对照，不按检验期结果重新选择。",
        "",
        "|合约|选定规则的限制|另一条规则|另一条训练期|另一条样本外|",
        "|---|---|---|---:|---:|",
    ]
    for v in series:
        alt = v["alternate"]
        lines.append(
            f"|{v['name']}|{'、'.join(v['reasons']) or '待独立复核'}|{alt['strategy']}|{pair(alt['training'])}|{pair(alt['test'])}|"
        )
    lines += [
        "",
        "## 对照原来的决策",
        "",
        f"逐轮核查[上次排查](../fill-diagnosis/report.md)的主样本 {data['inputs']:,} 轮。原系统只有 {sum(x['retained']['old'].get('CANDIDATE', 0) for x in series)} 份生猪规则候选。原始快照中 {sum(x['retained']['both'] for x in series)} 轮同时具备至少 30 根一分钟线和 12 根日线。历史 K 线只用于事后对照，不能补进当时的决策。",
        "",
        f"对 12 月 16 日至 21 日的四个交易日重新取数，逐合约核对来源摘要及日结果。{matched('outside_dates')} 轮在研究区间之后，其余 {data['inputs'] - matched('outside_dates')} 轮中 {matched('on_grid')} 轮落在策略观察分钟。{matched('on_time')} 轮在第 3 秒或之后且历史资料可判定，触发 {matched('timely_hits')} 轮，共 {matched('unique_timely_hits')} 个不同的合约与信号分钟。",
        "",
        f"在这 {matched('on_time')} 轮中，原策略模型有 {matched('on_time_defer')} 轮有效暂缓，其中 {cross('DEFER')} 轮对应新规则触发。按当时相同分钟对齐，未模拟模型会接受多少，也未声称当时已发布这些 K 线。详见[逐次对照和模拟去向](overlap.md)。",
        "",
        "|合约|原决策轮数|同分钟可判定且到时|原模型暂缓|对应新规则触发|所有来源的新触发|去重后|",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for v in series:
        x = v["cohort"]
        lines.append(
            f"|{v['name']}|{v['retained']['rounds']}|{x.get('on_time', 0)}|{x.get('on_time_defer', 0)}|{v['cross'].get('DEFER', 0)}|{x.get('timely_hits', 0)}|{x.get('unique_timely_hits', 0)}|"
        )
    lines += [
        "",
        "## 边界",
        "",
        "使用指定月份合约，未连续换月。分钟 OHLC 无法重建盘口、真实排队、分钟内的先后和发布延迟。样本部分日期已在较早诊断里看过，不是全新盲测。按 12 月 22 日项目费用和风险预算固定估算，未还原逐日费率、涨跌停、历史账户和组合占资。没有真实模型调用或运行账户订单。新策略仍需独立复核。",
        "",
        "[情景明细](report.html) · [方法与复算](README.md) · [冻结方案](protocol.json) · [原结果](results.json) · [复算](audit-summary.json) · [同日重取](repeat.json) · [项目验证](verification.json)",
    ]
    return "\n".join(lines) + "\n"


def page(data):
    template = (HERE / "report-template.html").read_text()
    check(template.count("__VERIFIED_DATA__") == 1, "TEMPLATE_DATA_SLOT")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True).replace("<", r"\u003c")
    return template.replace("__VERIFIED_DATA__", payload)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    data = collect()
    for name, body in (("report.md", markdown(data)), ("report.html", page(data))):
        file = HERE / name
        if args.record:
            file.write_text(body)
        check(file.read_text() == body, "RENDERED_REPORT_DIFFERS")
        print(name, len(body.encode()))


if __name__ == "__main__":
    main()
