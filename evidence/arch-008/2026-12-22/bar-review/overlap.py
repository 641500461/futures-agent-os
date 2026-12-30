"""Post-hoc link from existing observation minutes to the frozen bar replay.

Keep only minute labels, decision categories and trigger directions. The old
decision never changes the historical path or its per-day entry limit.
"""

import argparse
from collections import Counter
from datetime import datetime
from decimal import Decimal
import gzip
import json

from audit import read, check
from compare_source import CHECKS, match
from retained import summarize
from screen import OUT, HERE, COSTS, verified_report
from report import fmt, NAMES

ARCHIVE = HERE / "overlap.json.gz"
LABELS = {
    "HALTED": "此前已中断",
    "UNRESOLVED": "到期无退出价",
    "LIMIT": "同日已有开仓",
    "REJECTED": "未满足入场条件",
}


def gather():
    events = json.loads((OUT / "original-observations.json").read_text())
    allowed = {"boundary", "day", "days", "early", "minutes", "name", "old"}
    check(all(set(r) == allowed for r in events), "UNEXPECTED_OBSERVATION_DATA")
    slots = {}
    for n in COSTS:
        data = json.loads((OUT / "repeated" / (n + ".json")).read_text())
        slots[n] = {day: item["signals"] for day, item in data.items()}
    return dict(events=events, slots=slots)


def outcome(at, direction, receipt, daily, *, prior_halt=False):
    trade = receipt["trade"]
    if prior_halt:
        check(daily is None, "RESUMED_PATH")
        return "HALTED", None
    moment = datetime.fromisoformat(at)
    if trade and datetime.fromisoformat(trade["time"]) < moment:
        return "LIMIT", None
    if not trade or datetime.fromisoformat(trade["time"]) > moment:
        # Reasons are daily counts. Do not assign a particular rejection when
        # multiple attempts on the same day might have different causes.
        check(sum(receipt["rejections"].values()) > 0, "MISSING_ENTRY_REJECTION")
        return "REJECTED", None
    check(trade["direction"] == direction, "DIFFERENT_TRIGGER")
    if trade["status"] == "UNRESOLVED":
        check(daily is None, "UNRESOLVED_DAILY_RETURN")
        return "UNRESOLVED", None
    check(trade["status"] == "CLOSED", "INVALID_STATUS")
    check(trade["net"]["1"] == daily, "UNMATCHED_DAILY_RETURN")
    return "CLOSED", trade["net"]


def aligned(inputs, results, original, repeat, retained):
    events = inputs["events"]
    check(summarize(events) == retained and len(events) == retained["inputs"], "DIFFERENT_SOURCE_COHORT")
    check(set(inputs["slots"]) == set(COSTS), "DIFFERENT_SYMBOLS")
    cases = []
    for name, windows in inputs["slots"].items():
        label = repeat["instruments"][name]
        reference = results["instruments"][name]
        arm = reference["arm"]
        check(arm == label["arm"] and set(windows) == set(CHECKS), "WRONG_ARM_OR_DATE")
        receipts = {d["trading_day"]: d for d in original[name]}
        book = {}
        for day, grid in windows.items():
            info = receipts[day]
            histogram = Counter(grid.values())
            check(set(histogram) <= {"LONG", "SHORT", "UNAVAILABLE", "NO_SIGNAL"}, "UNKNOWN_GRID_LABEL")
            check(sum(histogram.values()) == info["slots"], "INCOMPLETE_GRID")
            check(histogram["UNAVAILABLE"] == info["slots"] - info["ready"], "UNAVAILABLE_COUNT")
            for side in ("LONG", "SHORT"):
                check(histogram[side] == info["arms"][arm]["directions"].get(side, 0), "DIRECTION_MISMATCH")
            book.update({(day, at): value for at, value in grid.items()})
        cohort = [e for e in events if e["name"] == name]
        totals = match(cohort, book)
        check(all(value == label[k] for k, value in totals.items()), "UNALIGNED_TOTALS")
        for e in cohort:
            at, day = e["boundary"], e["day"]
            direction = book.get((day, at))
            if e["early"] or direction not in ("LONG", "SHORT"):
                continue
            index = (results["calendar"][1] + results["calendar"][2]).index(day)
            paths = reference["test"]["paths"]
            outcomes = {
                k: outcome(
                    at,
                    direction,
                    receipts[day]["arms"][arm]["trials"][k],
                    path["daily"][index],
                    prior_halt=bool(reference["development"]["paths"][k]["unresolved"])
                    or None in path["daily"][:index],
                )
                for k, path in paths.items()
            }
            cases.append(dict(name=name, day=day, at=at, direction=direction, old=e["old"], paths=outcomes))
    check(len({(r["name"], r["day"], r["at"]) for r in cases}) == len(cases), "DUPLICATE_TIMELY_HIT")
    return sorted(cases, key=lambda r: (r["at"], r["name"]))


def notes(cases):
    check(all(e["old"] in {"DEFER", "OTHER"} for e in cases), "UNEXPECTED_OLD_CATEGORY")
    deferred = [e for e in cases if e["old"] == "DEFER"]
    others = len(cases) - len(deferred)
    counts = Counter(e["paths"]["180"][0] for e in deferred)
    check(not counts["UNRESOLVED"], "UNREPORTED_INTERRUPTION")
    main = [e["paths"]["180"][1] for e in deferred if e["paths"]["180"][0] == "CLOSED"]
    wins = sum(Decimal(n["1"]) > 0 for n in main)
    losses = sum(Decimal(n["1"]) < 0 for n in main)
    lines = [
        "# 原模型暂缓的时点，在历史回放中发生了什么",
        "",
        f"满足观察时点要求的 {len(cases)} 次新触发中，原模型明确暂缓 {len(deferred)} 次。其余 {others} 次无对应有效策略判断，单独标记。",
        "",
        f"在这 {len(deferred)} 次暂缓中，按原定等待 3 分钟、开平各一跳并计手续费，只有 {len(main)} 笔进入样本外计分，{wins} 盈、{losses} 亏。"
        f"另有 {counts['LIMIT']} 次在回放中当天已开过仓，{counts['REJECTED']} 次未满足入场条件，{counts['HALTED']} 次对应的路径此前已中断。",
        "",
        "匹配条件为同一合约、交易日及北京时间分钟。原快照须在该分钟第 3 秒或之后。夜盘的自然日可能早于交易日。三个等待情景各自沿用全时段回放的持仓、开仓次数及退出记录，未假设旧系统曾经开过这些仓。",
        "",
        "|北京时间|交易日|品种|方向|原判断|等待 1 分钟|等待 3 分钟|等待 4 分钟|",
        "|---|---|---|---|---|---:|---:|---:|",
    ]
    for e in cases:
        source = "暂缓" if e["old"] == "DEFER" else "无有效判断"
        direction = "多" if e["direction"] == "LONG" else "空"
        parts = [e["at"][5:16].replace("T", " "), e["day"][5:], NAMES[e["name"]], direction, source]
        for k in ("60", "180", "240"):
            status, net = e["paths"][k]
            parts.append(fmt(net["1"]) if status == "CLOSED" else LABELS[status])
        lines.append("|" + "|".join(parts) + "|")
    lines.extend(
        [
            "",
            "表内金额单位为元，正负对应各合约一手的假设净额。归类沿用每天第一笔符合条件的入场，未给未发生的交易分配收益，也没有合并成账户净额。",
            "",
            "这是一项事后核对。当时缺少必需的分钟线和日线，未测试真实模型会否同意这些候选。样本小且同一日期会有多个品种联动，不能据此认定原模型能预测损益。所有合约沿用原始历史筛选结论。",
            "",
            "[返回分品种报告](report.md) · [复算方法](README.md) · [重读结果](repeat.json)",
        ]
    )
    return "\n".join(lines) + "\n"


def verify(results, original, *, record=False):
    if record:
        inputs = gather()
        if ARCHIVE.exists():
            check(json.loads(gzip.decompress(ARCHIVE.read_bytes())) == inputs, "ORIGINAL_LABELS_CHANGED")
        else:
            encoded = json.dumps(inputs, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            ARCHIVE.write_bytes(gzip.compress(encoded, mtime=0))
    inputs = json.loads(gzip.decompress(ARCHIVE.read_bytes()))
    cases = aligned(inputs, results, original, read("repeat.json"), read("retained.json"))
    page = notes(cases)
    output = HERE / "overlap.md"
    if record and not output.exists():
        output.write_text(page)
    check(output.read_text() == page, "OVERLAP_CHANGED")
    return len(cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    archive = json.loads(gzip.decompress((HERE / "derived.json.gz").read_bytes()))
    print("Verified aligned observations", verify(verified_report(), archive["rows"], record=args.record))
