"""Render one portable project report and one per product. No market bars or external services."""

from __future__ import annotations
import argparse
from base64 import b64encode
import gzip
from html import escape

from five_check import REVIEW
from capital_study import OUTPUT
import structure_book as additional
from swing_base import HERE, PRODUCTS, CASES, SCOPES, NAMES, encode, read, publish, src, require, dates
from swing_book import operate, summary, stamp
from swing_eval import EVALUATION, TIMING, names, MIX
from swing_labels import MODE, REASONS, SCENARIOS, STATUS, EXTRA, HORIZONS, label, level, reason, explain
from swing_rules import POOLS, RULES
from swing_tape import read_product
from swing_statistics import total_years


STRUCTURE = {
    "crossing": "上一日的二十日变化、周趋势与当前十五分钟同向，末根五分钟放量突破前十一根区间。",
    "reclaim": "末十五分钟刺穿前四十五分钟的一边后返回区间，五分钟收回，日线或周线方向支持。",
    "resumption": "日周趋势与当日最近一小时方向一致。倒数第二根五分钟回撤，最后一根收回并突破前一根。",
}


def pack_ticket(order):
    f = order.priced
    x = order.leg
    return [
        order.begin,
        order.end,
        order.side,
        order.month,
        stamp(x.start_minute),
        stamp(x.end_minute),
        sum(x.marks),
        f.fee_in + f.fee_out,
        f.slip_in + f.slip_out,
        f.net,
        REASONS[x.reason],
        order.cap,
        order.risk,
        x.moves,
        x.gap,
        x.thin,
        additional.RULES[order.rule] if order.rule in STRUCTURE else label(order.rule),
    ]


def curve(p, frames, key, mode, trial):
    policy = {int(y): v for y, v in trial["choices"].items()} if "choices" in trial else key
    data = [r for r in frames if r.year >= min(policy)] if isinstance(policy, dict) else frames
    values = {}
    for style in ("base", "stress", "delay", "combined"):
        account = operate(p, data, policy, mode, style)
        require(summary(account) == trial["metrics"][style], "GRAPH_SOURCE")
        if style == "base":
            values["orders"] = [pack_ticket(v) for v in account.orders]
        values[style] = account.net
    return values


def describe(p, frames, key, mode, trial, fine, timing, series=None):
    m = trial["metrics"]
    b = m["base"]
    compare = {
        k: [m[k]["net"], m[k]["trades"], m[k]["dd"], m[k]["breach"]]
        for k in (additional.ALL_CASES if key in STRUCTURE else CASES)
    }
    years = [
        [
            y,
            b["counts"][y],
            b["annual"][y],
            m["stress"]["annual"][y],
            m["combined"]["annual"][y],
            b["halves"][y + "H1"],
            b["halves"][y + "H2"],
            label(trial["choices"][y]) if "choices" in trial else "",
        ]
        for y in sorted(b["annual"])
    ]
    bounds = [[k["width"], k["low"], k["corrected"], k["joint"]] for k in trial.get("bounds", [])]
    keys = (
        "net",
        "trades",
        "fee",
        "gross",
        "slip",
        "ex3",
        "pct",
        "dd",
        "dd_pct",
        "trough",
        "first",
        "last",
        "wins",
        "winrate",
        "factor",
        "overnights",
        "long",
        "worst",
        "breach",
        "over_cap",
        "gaps",
        "thin",
        "stages",
        "exits",
        "best",
    )
    return dict(
        **{k: b[k] for k in keys},
        compare=compare,
        years=years,
        bounds=bounds,
        recent=total_years(b, 2025),
        recentStress=total_years(m["stress"], 2025),
        path=series if series is not None else curve(p, frames, key, mode, trial),
        local=key in STRUCTURE,
        paired=trial.get("paired"),
        flow=trial.get("flow"),
        fine=fine,
        timing=timing,
        level=level(trial),
        why=reason(trial),
        passed=trial.get("gate", {}).get("strong", False),
        stage=trial.get("stage"),
    )


def auxiliary(p, inputs, new):
    records = additional.verified(p, inputs)
    details = {}
    for key, t in new["results"][p].items():
        series = {}
        for case in ("base", "stress", "delay", "combined"):
            book, _, _ = additional.operate(p, records, key, case)
            require(summary(book) == t["metrics"][case], "STRUCT_PLOT")
            series[case] = book.net
            if case == "base":
                series["orders"] = [pack_ticket(x) for x in book.orders]
        details[key] = describe(p, records, key, "budget", t, None, None, series)
    return details


def product(p, ev, timing, fine, pace, capital, inputs, new):
    frames = read_product(p)
    out = {}
    for q in SCOPES:
        report = ev["results"][q][p]
        rows = report["trials"]
        controls = {
            name: [
                label(name),
                entry["base"]["trades"],
                entry["base"]["net"],
                entry["stress"]["net"],
                entry["base"]["dd"],
            ]
            for name, entry in report["controls"].items()
        }
        detail = {}
        for k in names(p):
            result = fine["results"][q][p][k]
            require(result["net"] - result["delta"] == rows[k]["metrics"]["base"]["net"], "FIVE_LINK")
            detail[k] = describe(p, frames, k, q, rows[k], result, timing[q][p].get(k))
        out[q] = dict(rows=detail, controls=controls, head=report["exploratory"])
        pace.pace()
    out["budget"]["rows"].update(auxiliary(p, inputs, new))
    return dict(
        code=p,
        name=NAMES[p],
        methods=list(POOLS[p]) + list(MIX),
        accounts=out,
        focus=capital["focus"][p],
        risk=capital["risks"][p],
    )


def payload():
    ev = read(EVALUATION)
    timing = read(TIMING)
    fine = read(REVIEW)
    inputs = read(additional.SOURCE)
    new = read(additional.OUTCOME)
    capital = read(OUTPUT)
    pace = src.Pacer()
    index = {
        key: [label(key), explain(key), HORIZONS[RULES[key][0]] if key in RULES else ""] for key in (*RULES, *EXTRA)
    }
    index.update(
        {
            k: [
                additional.RULES[k],
                text + " 以信号结构设止损，收盘按最后一小时极值收紧，最多跨五个交易日。",
                "盘中结构",
            ]
            for k, text in STRUCTURE.items()
        }
    )
    pools = {q: {k: {c: ev["pools"][q][k][c] for c in ("base", "stress", "combined")} for k in MIX} for q in SCOPES}
    return dict(
        calendar=dates()[0],
        order=PRODUCTS,
        modes=MODE,
        conditions={**SCENARIOS, "flat": "独立日内平仓"},
        structure=list(STRUCTURE),
        shared=capital["shared"],
        cases=CASES,
        stages=STATUS,
        info=index,
        counts=ev["summary"],
        pools=pools,
        products={p: product(p, ev, timing, fine, pace, capital, inputs, new) for p in PRODUCTS},
    )


def render(ui, code=None):
    tpl = (HERE / "dashboard.html.in").read_text()
    records = ui
    if code:
        records = dict(ui, order=[code], products={code: ui["products"][code]})
    title = (NAMES[code] if code else "十品种") + "波段回测"
    linked = "../" if code else ""
    content = b64encode(gzip.compress(encode(records), compresslevel=6, mtime=0)).decode()
    count = sum(
        rec["passed"]
        for entry in records["products"].values()
        for a in entry["accounts"].values()
        for rec in a["rows"].values()
    )
    extra = sum(
        rec["passed"]
        for entry in records["products"].values()
        for rec in entry["accounts"]["budget"]["rows"].values()
        if rec["local"]
    )
    status = f"原始 {len(records['products']) * 30} 项检验中，{count - extra} 项通过全部历史条件。追加探索 {len(records['products']) * 3} 项，通过 {extra} 项"
    hint = f"{NAMES[code]} · {code}" if code else "十品种 · 跨日持仓"
    href = "../report.html#" + code if code else "findings.md"
    name = "查看十品种" if code else "分品种研究结论"
    for k, v in dict(TITLE=title, STATUS=status, SCOPE=hint, GO=href, MORE=name, ROOT=linked, CONTENT=content).items():
        tpl = tpl.replace("@@" + k + "@@", escape(v, quote=True))
    require("@@" not in tpl and "https://" not in tpl and "http://" not in tpl, "PAGE_BOUNDARY")
    return tpl.encode()


def run(check=False):
    ui = payload()
    page = render(ui)
    publish(HERE / "report.html", page, check)
    parts = 0
    for p in PRODUCTS:
        file = render(ui, p)
        parts += len(file)
        publish(HERE / "products" / (p + ".html"), file, check)
    print("interactive", len(page), "products", len(PRODUCTS), "product_bytes", parts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
