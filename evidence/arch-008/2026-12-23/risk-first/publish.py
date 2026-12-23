"""Self-contained human export. Never reads raw market data, contacts a service or edits a frozen choice."""

from __future__ import annotations

import base64
import csv
import gzip
from io import StringIO
import json
from collections import Counter
import argparse
from decimal import Decimal
from riskbase import HERE, POOLS, NAMES, LABELS, SLOTS, require
from ledger import CASES
from assessment import RECENT, measures
from study import run, lock

PORT = "portfolio"
BOOKS = {**NAMES, PORT: "共享资金"}
GROUPS = {"known": "2021 年起", "recent": "2024 年起", "walk": "半年滚动"}
REASONS = {
    "full_paths": "存在缺失退出",
    "coverage": "覆盖率",
    "sample": "交易笔数",
    "halves": "半年持续性",
    "balanced": "剔除最佳三笔",
    "risk": "超预算亏损",
    "source": "持仓日缺数据",
    "base": "主净额",
    "double": "两跳滑点",
    "stress": "成本加压",
    "later": "延迟入场",
    "combined": "联合加压",
    "thin": "薄量",
    "loose": "门槛八折",
    "tight": "门槛提高两成",
    "snapshot": "快照预算",
    "direction": "反向对照",
    "resampling": "重采样下界",
}
EXIT = {"time": "到时", "target": "目标", "stop": "止损"}
STEPS = {
    "scheduled": "预定时点",
    "data": "资料不足",
    "silent": "无触发",
    "raw": "方向信号",
    "veto": "状态不符",
    "already": "当日已开仓",
    "occupied": "其他信号占用",
    "risk": "超预算",
    "funds": "保证金或资金不足",
    "reward": "目标不足",
    "submitted": "可尝试",
    "expired": "等候时已触及保护价",
    "band": "超出区间",
    "no_print": "无成交价",
    "gap_before": "等待缺线",
    "no_exit": "退出失败",
    "filled": "完整成交",
}


def money(v, signed=True):
    if v is None:
        return "—"
    fmt = "+,.2f" if signed and v else ",.2f"
    return format(Decimal(int(v)) / 100, fmt).replace("-", "−")


def raw(v):
    return "" if v is None else f"{Decimal(int(v)) / 100:.2f}"


def csv_file(rows):
    fh = StringIO(newline="")
    w = csv.writer(fh, lineterminator="\n")
    w.writerows(rows)
    return fh.getvalue().encode("utf-8-sig")


def clock_label(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def chapters(results):
    for group in GROUPS:
        data = results["known"]
        for p in BOOKS:
            if p not in data.books or (group == "walk" and p == PORT):
                continue
            all_paths = data.books[p]
            if group == "walk":
                if "walk_base" not in all_paths:
                    continue
                paths = {k[5:]: v for k, v in all_paths.items() if k.startswith("walk_")}
            elif group == "recent":
                if not any(d >= RECENT for d in all_paths["base"].daily):
                    continue
                paths = {k: v.cut(RECENT) for k, v in all_paths.items() if k in CASES}
            else:
                paths = {k: v for k, v in all_paths.items() if k in CASES}
            yield group, p, paths


def verdict(results):
    statuses = {}
    for p in NAMES:
        if p not in results["known"].products:
            continue
        k = results["known"].products[p]
        eligible = {
            "all": k["all"]["passed"],
            "recent": k.get("recent", {}).get("passed"),
            "walk": k.get("walk", {}).get("passed"),
        }
        nominated = all(v is True for v in eligible.values())
        statuses[p] = {**eligible, "new_data_only": nominated}
    return dict(
        products=statuses,
        wait_for_forward=[p for p, v in statuses.items() if v["new_data_only"]],
        model_ready=[],
        model_calls=0,
        simulation_activations=[],
        trading_authority=False,
        review="INDEPENDENT_REVIEW_PENDING",
    )


def comparison(results):
    rows = [
        [
            "区间",
            "品种",
            "代码",
            "情景",
            "路径状态",
            "开始",
            "结束",
            "交易日",
            "初始权益元",
            "期末权益元",
            "笔数",
            "胜率%",
            "盈利因子",
            "毛利元",
            "手续费元",
            "滑点元",
            "薄量扣减元",
            "净额元",
            "净收益率%",
            "日末最大回撤元",
            "剔除最佳三笔元",
            "最大盈利元",
            "最差交易元",
            "单笔超限",
            "最大保证金元",
        ]
    ]
    stages = [["区间", "品种", "代码", "规则或合并", "情景", *STEPS.values()]]
    trades = [
        [
            "样本",
            "口径",
            "品种或组合",
            "情景",
            "交易日",
            "品种",
            "合约",
            "规则",
            "方向",
            "信号时刻",
            "入场时刻",
            "退出时刻",
            "退出原因",
            "毛利元",
            "手续费元",
            "滑点元",
            "薄量扣减元",
            "净额元",
            "入场前权益元",
            "退出后权益元",
            "单笔上限元",
            "最差入场风险元",
            "实际入场预估风险元",
            "保证金预留估算元",
            "止损跳数",
            "目标跳数",
            "入场半宽跳数",
            "跳空止损",
            "同分钟双触",
            "薄量",
            "趋势",
            "波动状态",
        ]
    ]
    for g, p, paths in chapters(results):
        for k, book in paths.items():
            z = measures(book)
            prefix = [GROUPS[g], BOOKS[p], p, CASES[k].title]
            if not z["complete"]:
                rows.append([*prefix, "中断 " + z["at"]] + [""] * (len(rows[0]) - 5))
                continue
            rows.append(
                [
                    *prefix,
                    "完整",
                    min(book.daily),
                    max(book.daily),
                    z["days"],
                    raw(z["start"]),
                    raw(z["finish"]),
                    z["trades"],
                    z["winrate"],
                    z["factor"],
                    *(raw(z[v]) for v in ("gross", "fee", "slip", "adjustment", "net")),
                    z["pct"],
                    *(raw(z[v]) for v in ("dd", "ex3", "best", "worst")),
                    z["breach"],
                    raw(z["peak_margin"]),
                ]
            )
            for name, c in [("合并", book.stages)] + [
                (LABELS[rule], book.slots.get((p, rule), Counter())) for rule in POOLS.get(p, ())
            ]:
                stages.append([*prefix[:3], name, prefix[3], *[c[s] for s in STEPS]])
            if g == "recent" or k not in ("base", "stress", "unfiltered"):
                continue
            for t in book.deals:
                trades.append(
                    [
                        "全期样本",
                        "滚动" if g == "walk" else "固定",
                        BOOKS[p],
                        CASES[k].title,
                        t.date,
                        BOOKS[t.product],
                        t.symbol,
                        LABELS[t.code],
                        "多" if t.side == 1 else "空",
                        SLOTS[t.code],
                        clock_label(t.time_in),
                        t.time_out,
                        EXIT[t.kind],
                        *[
                            raw(n)
                            for n in (
                                t.gross,
                                t.fee,
                                t.slip,
                                t.adjustment,
                                t.net,
                                t.before,
                                t.after,
                                t.cap,
                                t.reserve,
                                t.entry_risk,
                                t.margin,
                            )
                        ],
                        t.stop_ticks,
                        t.target_ticks,
                        t.band_ticks,
                        t.jump,
                        t.both,
                        t.thin,
                        {-1: "下行", 1: "上行", 0: "震荡"}[t.trend],
                        {-1: "低", 1: "高", 0: "常态"}[t.volatility],
                    ]
                )
    return {"summary.csv": csv_file(rows), "reasons.csv": csv_file(stages), "trades.csv": csv_file(trades)}


def explain(results):
    rolls = [["区间", "交易日", "品种", "旧合约", "新合约"]]
    slots = [
        [
            "区间",
            "品种",
            "观察时刻",
            "独立规则",
            "情景",
            "笔数",
            "毛利元",
            "手续费元",
            "滑点元",
            "净额元",
            "最大回撤元",
            "剔除最佳三笔元",
            "单笔超限",
        ]
    ]
    walk = [
        [
            "品种",
            "评估半年",
            "训练起",
            "训练止",
            "规则",
            "训练笔数",
            "主净额元",
            "加压净额元",
            "延迟净额元",
            "八折净额元",
            "提高两成净额元",
            "未过条件",
            "是否选定",
            "当期执行",
            "实际笔数",
            "当期主净额元",
            "当期加压净额元",
        ]
    ]
    for group, study in results.items():
        for stamp, p, old, new in study.changes:
            rolls.append([GROUPS[group], stamp, NAMES[p], old, new])
        for p, z in study.products.items():
            for code, x in z["components"].items():
                for k, m in x.items():
                    slots.append(
                        [
                            GROUPS[group],
                            NAMES[p],
                            SLOTS[code],
                            LABELS[code],
                            CASES[k].title,
                            m.get("trades"),
                            *(raw(m.get(c)) for c in ("gross", "fee", "slip", "net", "dd", "ex3")),
                            m.get("breach"),
                        ]
                    )
            if "walk" not in z:
                continue
            w = z["walk"]
            b = w["metrics"]["base"]
            for r in w["log"]:
                key = r["target"]
                for code, record in r["arms"].items():
                    nets = record["nets"]
                    active = r["choice"] == code
                    walk.append(
                        [
                            NAMES[p],
                            key,
                            r["prior"][0],
                            r["prior"][-1],
                            LABELS[code],
                            sum(record.get("fills", {}).values()),
                            *[raw(nets[k]) for k in ("base", "stress", "later", "loose", "tight")],
                            " / ".join(record["failed"]),
                            int(active),
                            LABELS.get(r["choice"], "持有现金"),
                            b["counts"][key] if active else "",
                            raw(b["halves"][key]) if active else "",
                            raw(w["metrics"]["stress"]["halves"][key]) if active else "",
                        ]
                    )
    return {"rolls.csv": csv_file(rolls), "components.csv": csv_file(slots), "walk.csv": csv_file(walk)}


def payload(results):
    ids = {}
    chart = {}
    for g, p, paths in chapters(results):
        record = {}
        for k, b in paths.items():
            stats = measures(b)
            require(stats["complete"], "UNPRICED_POSITION")
            ticks = []
            for t in b.deals:
                item = (
                    t.date,
                    t.product,
                    t.symbol,
                    t.code,
                    t.side,
                    clock_label(t.time_in),
                    t.time_out,
                    EXIT[t.kind],
                    t.gross,
                    t.fee,
                    t.slip,
                    t.adjustment,
                    t.net,
                    t.cap,
                    t.reserve,
                    t.margin,
                    t.stop_ticks,
                    t.target_ticks,
                    t.band_ticks,
                    t.jump,
                    t.both,
                    t.thin,
                    t.entry_risk,
                )
                ticks.append(ids.setdefault(item, len(ids)))
            concise = {
                v: stats[v]
                for v in (
                    "net",
                    "pct",
                    "start",
                    "dd",
                    "wins",
                    "trades",
                    "factor",
                    "positive",
                    "negative",
                    "ex3",
                    "fee",
                    "gross",
                    "slip",
                    "adjustment",
                    "breach",
                    "halves",
                    "counts",
                    "stages",
                    "days",
                    "idle",
                )
            }
            record[k] = dict(**concise, legs=ticks)
        data = results["known"]
        notes, lower, filters = [], [], None
        if p != PORT and g != "walk":
            r = data.products[p]["recent" if g == "recent" else "all"]
            notes = [REASONS[k] for k in r["failed"]]
            lower = [[x["block"], x["low"]] for x in r["bounds"]]
            filters = r["pairs"]
        chart.setdefault(g, {})[p] = dict(
            cases=record,
            first=min(paths["base"].daily),
            last=max(paths["base"].daily),
            issues=notes,
            bounds=lower,
            filters=filters,
        )
    return dict(
        charts=chart,
        rows=list(ids),
        products=BOOKS,
        slots=LABELS,
        clock=SLOTS,
        pools=POOLS,
        periods=GROUPS,
        cases={k: v.title for k, v in CASES.items()},
        steps=STEPS,
        choice=verdict(results),
    )


def html(results):
    data = json.dumps(payload(results), ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    encoded = base64.b64encode(gzip.compress(data, compresslevel=7, mtime=0)).decode()
    template = (HERE / "dashboard.html.in").read_text()
    require(template.count("{{MODEL}}") == 1, "NO_TEMPLATE")
    return template.replace("{{MODEL}}", encoded).encode()


def export(results):
    files = {**comparison(results), **explain(results)}
    files["review.json"] = (json.dumps(verdict(results), ensure_ascii=False, indent=2) + "\n").encode()
    files["report.html"] = html(results)
    return files


def write(files, check=False, folder=HERE):
    for name, content in files.items():
        path = folder / name
        if check:
            require(path.read_bytes() == content, "CHANGED_OUTPUT_" + name)
        else:
            require(not path.exists() or path.read_bytes() == content, "UNEXPECTED_OVERWRITE_" + name)
            if not path.exists():
                path.write_bytes(content)
        print(name, len(content))


def release():
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    options = a.parse_args()
    require(lock("known").is_file(), "SCOPE_REQUIRED")
    studies = {"known": run("known", True)}
    write(export(studies), options.check)


if __name__ == "__main__":
    release()
