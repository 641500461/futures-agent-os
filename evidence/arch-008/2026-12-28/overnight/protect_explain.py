"""Offline explanation of the two controls and six post-hoc portfolios. No new market or account inputs."""

from __future__ import annotations

import argparse
import json

from protect_rules import HERE, PRODUCTS, PP, CU, HOG, NAMES, DAYS, read, require, publish
from protect_eval import STARTS, BOTH
from protect_cross import STORE, PLAN, SCOPE, ATTR
from protect_dependence import members
from protect_contributions import OUTPUT, WIDTH, FLAGS, FULL
from protect_lag import OUTPUT as LAGS, SHIFTS, CLOCK
from protect_labels import SEATS
from swing_book import stamp

TEMPLATE = HERE / "explain.html.in"
DEST = HERE / "explain.html"
FOCUS = "S2-GN-HS-two"
MARKER = "__BOOK_DATA__"
NICKNAMES = {
    "S2": "回踩空头",
    "SA": "固定止损空头",
    "GN": "跳空过滤",
    "CFS": "固定结构",
    "CA": "相对结构",
    "HS": "跟踪",
    "HT": "2R 止盈",
}


def caption(name):
    pp, cu, lh, seats = name.split("-")
    require(tuple(p for p, k, tier in SCOPE[name].rules[:3]) == (PP, CU, HOG), "ORDER")
    prefix = {FOCUS: "原预设", PLAN["probe"]: "补充预设"}.get(name, "观察")
    return f"{prefix} · 沪铜{NICKNAMES[cu]} · {SEATS[seats]}"


def bridge(v):
    if not v:
        return None
    logs = []
    for key in ("lost", "added"):
        for p, month, entry, side, end, net in v["skip"][key]:
            logs.append(
                [
                    "失去" if key == "lost" else "新增",
                    NAMES[p],
                    month,
                    "多" if side == 1 else "空",
                    stamp(entry),
                    stamp(end),
                    net,
                ]
            )
    return dict(
        logs=logs,
        rows=[[v[k][f] for f in ("trades", "net", "cu", "year2024", "tail")] for k in ("full", "skip", "absent")],
    )


def snapshot(y, c, v, parts, lag, attrs):
    m = v["metrics" if y == 2021 else "recent"][c]
    bounds = v["bounds" if y == 2021 else "recent_bounds"][c]
    require(len(bounds) == 3 and m["net"] == parts["states"][FULL]["net"], "CAPITAL")
    data = []
    for p in PRODUCTS:
        effect = parts["increments"][p]
        direct = attrs[p]["net"]
        excluded = parts["states"][FULL ^ FLAGS[p]]
        data.append(
            dict(
                direct=direct,
                marginal=m["net"] - excluded["net"],
                no=excluded["net"],
                noTail=excluded["tail"],
                net=effect["net"],
                tail=effect["tail"],
                dd=effect["drawdown"],
            )
        )
    require(
        sum(v["direct"] for v in data) == m["net"] and sum(v["net"] for v in data) == WIDTH * m["net"], "FIVE_MARKETS"
    )
    later = []
    if c == "stress" and lag:
        for clock in SHIFTS:
            last = lag[clock]["states"][FULL]
            later.append([CLOCK[clock], last["net"], last["tail"], last["drawdown"]])
    return dict(
        net=m["net"],
        dd=m["dd"],
        gross=m["gross"],
        fee=m["fee"],
        slip=m["slip"],
        count=m["trades"],
        win=m["winrate"],
        pf=m["factor"],
        tail=m["after_both"],
        best=m["best_year"],
        year=m["net"] - m["after_year"],
        top=m["after_year"] - m["after_both"],
        lower=min(r["corrected"] for r in bounds),
        annual=m["annual"],
        rolling=m["rolling"],
        parts=data,
        miss=bridge(parts["copper"]),
        lag=later,
    )


def payload():
    cash = read(STORE)["accounts"]
    attrs = read(ATTR)
    contrib = read(OUTPUT)
    lags = read(LAGS)
    keep = members(
        {"2021": {n: v["metrics"] for n, v in cash.items()}, "2023": {n: v["recent"] for n, v in cash.items()}}
    )
    names = [
        FOCUS,
        PLAN["probe"],
        *sorted(keep, key=lambda n: (n.split("-")[1], ("one", "two", "opposite").index(n.split("-")[-1]))),
    ]
    require(len(names) == 8 and set(names) == set(contrib["2021"]["base"]), "PANEL_MEMBERS")
    records = []
    for name in names:
        v = cash[name]
        require(not v["gate"]["full"], "NO_PROMOTION")
        pp, cu, hog, slots = name.split("-")
        line = (
            f"聚丙烯{NICKNAMES[pp]} 2R，沪铜{NICKNAMES[cu]}"
            + ("，" if cu == "GN" else "且浮盈达到 1R 才过夜，")
            + f"生猪空头{NICKNAMES[hog]}，棉花周初动量和收缩突破，豆油顺周线突破。"
        )
        out = {}
        for y in STARTS:
            for c in BOTH:
                out[f"{y}-{c}"] = snapshot(
                    y,
                    c,
                    v,
                    contrib[str(y)][c][name],
                    lags[str(y)].get(name),
                    attrs[str(y)][c]["details"][name]["parts"],
                )
        records.append(dict(key=name, label=caption(name), description=line, cases=out))
    return dict(markets=[NAMES[p] for p in PRODUCTS], start=DAYS[0], end=DAYS[-1], orders=WIDTH, records=records)


def render():
    data = json.dumps(payload(), ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).replace(
        "<", "\\u003c"
    )
    text = TEMPLATE.read_text(encoding="utf-8")
    require(text.count(MARKER) == 1, "EXPLAIN_DATA")
    return text.replace(MARKER, data)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    publish(DEST, render().encode(), arg.parse_args().check)
    print("Verified offline attribution for eight accounts and 32 cases.")
