"""Self-contained Chinese desktop reports and machine-readable account, annual, execution and gate tables."""

from __future__ import annotations
from collections import defaultdict
from pathlib import Path
import argparse
import json

from comp_rules import (
    HERE,
    DAYS,
    FIRST,
    STARTS,
    BOTH,
    START,
    PRODUCTS,
    TIERS,
    NAMES,
    CORE,
    HOG,
    PP,
    SPECS,
    EXITS,
    PRIMARY,
    LATE,
    require,
    src,
    publish,
    read,
    source,
)
from comp_book import build, operate, MODES, view
from comp_contribution import OUT as CONTRIBUTION, curve
from comp_eval import CASH, RESULT, PAIR
from comp_margins import OUT as MARGINS
from comp_reference import REF, WALK
from comp_effects import OUT as EFFECTS
from comp_fragility import OUT as MISSES
from comp_windows import OUT as WINDOWS
from quality_output import detail_ticket
from quality_contrast import bounds, robust
from size_output import overview, serial, WHY, LABEL, REASONS, FAILURES, DESCRIPTIONS
from protect_labels import content

COMBOS = {
    "pp.normal": "聚丙烯按预算加手",
    "pp.local": "聚丙烯用自身盈利加手",
    "pp.trend": "聚丙烯日周同向加手",
    "old5.one": "五品种固定一手",
    "local.PP": "用自身盈利加手",
    "fade": "双品种 · 日内反转",
    "follow": "双品种 · 日内顺势",
    "pullback": "双品种 · 回撤确认",
    "swing": "双品种 · 顺势波段",
    "swing2": "双品种 · 回撤波段",
}
CU_NAMES = {"CA": "原保护", "CS": "原定开盘参照", "CM": "三根收盘均值", "CH": "半倍止损距离"}
ADDED = {
    "FB": "棉花窄幅后突破",
    "FT": "棉花首小时回撤",
    "FR": "棉花假突破反转",
    "FN": "棉花窄幅波段",
    "FP": "棉花回撤波段",
    "YR": "豆油跳动后反转",
    "YB": "豆油相对强势",
    "YT2": "豆油假突破反转",
    "YN": "豆油相对强弱波段",
    "YP": "豆油反转波段",
}
COSTS = {k: v.replace("核心", "全体").replace("晚一档", "晚15分钟") for k, v in LABEL.items()}
COSTS["stress"] = "双倍手续费和双跳"
COSTS["double"] = "仅滑点双跳"
WINDOW_LABELS = {
    "base": "基础成本",
    "stress": "加压",
    "plus5_stress": "加压晚 5 分钟",
    "plus10_stress": "加压晚 10 分钟",
    "combined": "加压晚 15 分钟",
    "extra_tick_fixed": "全手数再多一跳",
    "without_hog": "去生猪重排",
    "fixed_without": "固定原组合去生猪",
    "no_winning_hog": "生猪正收益归零",
    "omit_best_hog": "错过最赚生猪并重排",
    "loss_of_best": "错过最赚交易并重排",
}


def label(n):
    if n in COMBOS:
        return COMBOS[n]
    if n in PRODUCTS:
        return NAMES[n] + ("按预算加手" if n == PP else "原规则一手")
    if n.startswith("clock."):
        return "铜参照 · " + COMBOS[n.split(".")[1]].split(" · ")[1]
    plan = SPECS[n]
    if plan["extra"]:
        return ADDED[plan["extra"][0]]
    return "沪铜 · " + CU_NAMES[plan["exit"]]


def product_info():
    result = overview()
    coverage = read(source.INDEX)["coverage"]
    for p, v in result.items():
        a = coverage[p]
        v.update(
            name=NAMES[p],
            rule=CORE[p],
            description=DESCRIPTIONS[CORE[p]],
            budget=TIERS[p],
            first=DAYS[5 if p == HOG else 0],
            last=DAYS[-1],
            bars=a["main_5m"],
            bars15=a["main_bars"],
            days=a["main_days"],
            warm=a.get("skip_warm", 0),
            roll_skipped=a.get("skip_roll", 0),
            ready=a["ready"],
            later_bars=a.get("later_5m", 0),
        )
    require(sum(len(r["rolls"]) for r in result.values()) == 152, "ROLLS")
    return result


def fixed(n):
    plan = SPECS[n]
    extra = plan["extra"]
    return dict(
        title=label(n),
        mode=MODES[n],
        cu=plan["exit"],
        extra=extra,
        why="。".join(ADDED[k] + "，" + LATE[k][3] for k in extra),
        pp=(
            "自身已实现盈利支持加手"
            if MODES[n].endswith(".local")
            else "日周同向才加手"
            if n == "pp.trend"
            else "固定一手"
            if MODES[n].endswith(".one")
            else "按预算加手"
        ),
    )


def source_data():
    return dict(
        terms=product_info(),
        funds=read(CASH),
        results=read(RESULT)["accounts"],
        pairs=read(PAIR),
        check=read(REF)["results"],
        windows=read(WINDOWS),
        contrib=read(CONTRIBUTION),
        margins=read(MARGINS),
        walk=read(WALK),
        effects=read(EFFECTS),
        fragile=read(MISSES),
    )


def controller(x, y, n, c, v, tables, intern):
    journal = []
    b = operate(x, n, c, y, journal=journal)
    funds = v["funds"][str(y)]
    row = funds["scores"][n][c]
    raw = funds["daily"][n][c]
    ref = v["check"][str(y)][n][c]
    require(raw["net"] == b.net and len(b.orders) == row["trades"] and row["net"] == b.cash - START, "BOOK")
    tags = dict(account=n, start=y, cost=c)
    indexes = []
    for o in b.orders:
        t = detail_ticket(view(x, n, c), o, c)
        t["date"] = DAYS[t["i"]]
        t["checks"] = getattr(o.leg, "checks", [])
        require(
            len(t["trace"]) == len(t["marks"]) and sum(t["marks"]) == t["net"] == t["gross"] - sum(t["cost"]), "DETAIL"
        )
        token = serial(t)
        if token not in intern:
            intern[token] = len(intern)
        indexes.append([intern[token], o.before, o.cap])
        tables["orders"].append(
            dict(
                **tags,
                day=t["date"],
                market=t["p"],
                code=t["k"],
                delivery=t["contract"],
                side=t["side"],
                lots=t["n"],
                entry=t["start"],
                exit=t["end"],
                reason=t["why"],
                gross=t["gross"],
                fee=sum(t["cost"][:2]),
                slip=sum(t["cost"][2:]),
                net=t["net"],
                budget=o.cap,
                risk=t["used"],
                reserve=t["funded"],
                margin=t["margin"],
                opening_equity=o.before,
                days=len(t["marks"]),
                intraday=int(len(t["marks"]) == 1),
                late=int(t["k"] in LATE),
            )
        )
    rejected = []
    for s, cash, cap, target, ask, got, risk, reserve, code in journal:
        if code != "trades":
            rejected.append([s.i, s.p, s.k, s.cut, s.side, s.risk, s.reserve, cap, code])
    require(len(rejected) + len(indexes) == row["signals"], "ATTEMPTS")
    annual = {}
    market = {}
    for period, cut in row["annual"].items():
        sub = [o for o in b.orders if DAYS[o.signal.i][:4] == period]
        gains = sum(o.priced.net for o in sub if o.priced.net > 0)
        costs = sum(sum(o.priced[:4]) for o in sub)
        obs = dict(
            net=cut,
            trades=len(sub),
            lots=sum(o.quantity for o in sub),
            wins=sum(o.priced.net > 0 for o in sub),
            gain=gains,
            loss=gains - cut,
            costs=costs,
            day=sum(o.begin == o.end for o in sub),
            hog=sum(o.priced.net for o in sub if o.signal.p == HOG),
            late=sum(o.priced.net for o in sub if o.signal.k in LATE),
        )
        require(obs["trades"] == row["counts"][period] and sum(o.priced.net for o in sub) == cut, "YEAR")
        annual[period] = obs
        tables["annual"].append(dict(**tags, year=period, **obs))
    for p in PRODUCTS:
        sub = [o for o in b.orders if o.signal.p == p]
        market[p] = dict(
            net=sum(o.priced.net for o in sub),
            trades=len(sub),
            lots=sum(o.quantity for o in sub),
            risk=sum(o.risk for o in sub),
            loss=-sum(min(o.priced.net, 0) for o in sub),
            hold=sum(o.end - o.begin + 1 for o in sub),
            margin=max((o.leg.margin for o in sub), default=0),
        )
    z = v["results"][n]
    intervals = z["bounds" if y == 2021 else "recent_bounds"][c]
    tests = funds["screen"].get(n, {}).get(c, {})
    mark = curve(b.days, b.net)
    controls = dict(
        floor=bounds(intervals),
        robust=robust(intervals),
        extra_tick=ref["standard"]["plus_tick"],
        tariff=ref["tariff"]["net"],
        twice=ref["x20"]["net"],
        funding=ref["x20"]["margin_days"],
    )
    scenario = {
        k: {u: a[u] for u in ("net", "dd", "dd_pct", "trades", "lots", "factor", "fee", "slip", "breach", "late")}
        for k, a in funds["scores"][n].items()
    }
    if c == "stress":
        for case, zv in scenario.items():
            tables["scenarios"].append(
                dict(
                    account=n,
                    start=y,
                    case=case,
                    **{u: q for u, q in zv.items() if u != "late"},
                    afternoon=zv["late"]["net"],
                )
            )
    keys = (
        "net",
        "dd",
        "dd_pct",
        "pct",
        "trades",
        "lots",
        "factor",
        "winrate",
        "fee",
        "slip",
        "gross",
        "best",
        "worst",
        "ex3",
        "late",
        "flow",
        "exits",
        "peak_risk",
        "peak_margin_bound",
        "peak_reserve",
        "breach",
        "exceeded_plan",
        "positive",
        "negative",
        "active_dates",
        "signals",
    )
    tables["summary"].append(
        dict(
            **tags,
            **{k: row[k] for k in keys if not isinstance(row[k], dict)},
            late_trades=row["late"]["count"],
            late_net=row["late"]["net"],
            hog_trades=market[HOG]["trades"],
            hog_net=market[HOG]["net"],
            one_sided=controls["floor"][0],
            adjusted=controls["floor"][1],
            wide=controls["floor"][2],
        )
    )
    return dict(
        m={k: row[k] for k in keys},
        curve=mark,
        checks=controls,
        tests=tests,
        annual=annual,
        market=market,
        scenarios=scenario,
        journal=raw["net"],
        fills=indexes,
        rejected=rejected,
    )


def extra(v):
    margins = v["margins"]
    result = {}
    for k, j in v["contrib"].items():
        a = margins["subsets"][k]
        panel = "/".join(k.split("/")[:2])
        result[k] = dict(
            **j,
            subsets=a["parts"],
            edges=[r for r in a["edges"] if r["asset"] == HOG],
            drop=a["drawdown"],
            misses=margins["missed"][panel]["summary"] if k.endswith("/stress") else None,
        )
    return result


def panel(x, p, v, tables, pace):
    names = [n for n, z in SPECS.items() if z["scope"] == p]
    accounts = {}
    intern = {}
    for n in names:
        periods = {}
        gate = v["results"][n]["gate"]
        tables["screen"].append(
            dict(
                account=n,
                market=p,
                title=label(n),
                economic=gate["cost_and_tail"],
                complete=gate["full"],
                retained=gate.get("retained"),
                unchanged=gate.get("unchanged"),
                improved=gate.get("improved"),
                alternative=gate.get("alternative"),
                reasons="|".join(gate["failed"]),
            )
        )
        for y in STARTS:
            for c in BOTH:
                periods[f"{y}/{c}"] = controller(x, y, n, c, v, tables, intern)
        accounts[n] = dict(
            info=fixed(n), periods=periods, gate=gate, windows=v["windows"][n]["periods"] if p == "pool" else {}
        )
        pace.pace()
    pairs = {}
    for y, rows in v["pairs"].items():
        for key, z in rows.items():
            if z["from"] not in names:
                continue
            require(z["to"] in names, "PAIR_SCOPE")
            for c in BOTH:
                d = z[c]
                lo = bounds(d["bounds"])
                row = dict(floor=lo, quality=d["quality"], retained=d["hog"]["retained"], **d["change"])
                pairs.setdefault(key, {})[y + "/" + c] = row
                tables["pairs"].append(
                    dict(
                        pair=key,
                        start=int(y),
                        cost=c,
                        net=d["delta"],
                        gross=d["gross"],
                        costs=d["costs"],
                        low=lo[0],
                        corrected=lo[1],
                        strong=lo[2],
                        quality=d["quality"],
                        unchanged=d["hog"]["identical"],
                        hog_gone=d["hog"]["lost"],
                        hog_net=d["hog"]["delta"],
                        new=d["change"]["extra"],
                        removed=d["change"]["lost"],
                        reprice=d["change"]["repriced"],
                    )
                )
    return dict(
        mode="pure_script",
        market=p,
        authority="RESEARCH_ONLY",
        promotion=False,
        schedule_change=False,
        units="fen",
        source="TqSdk 3.10.2 · 5 分钟、15 分钟、首小时、日线、已完结周线",
        seed=START,
        days=DAYS,
        from_day={str(y): FIRST[y] for y in STARTS},
        products=v["terms"],
        account=p if p != "pool" else PRIMARY,
        accounts=accounts,
        exits=EXITS,
        late=LATE,
        labels=COSTS,
        why=WHY,
        reasons=REASONS,
        failures=FAILURES,
        windowLabels=WINDOW_LABELS,
        pairs=pairs,
        tickets=[json.loads(t) for t in intern],
        evidence=extra(v) if p == "pool" else {},
        walk=v["walk"]["out"] if p == "pool" else {},
        effects={k: v["effects"][k] for k in ("details", "gate", "windows")} if p == "pool" else {},
        fragile=v["fragile"] if p == "pool" else {},
    )


def filename(p):
    return "overview-result.json" if p == "pool" else "products/" + p + "-result.json"


def save_tables(check=False, out=HERE):
    v = source_data()
    x = build()
    tables = defaultdict(list)
    pace = src.Pacer()
    for p in ("pool", *PRODUCTS):
        body = panel(x, p, v, tables, pace)
        publish(out / filename(p), (serial(body) + "\n").encode(), check)
        print(p, len(body["accounts"]), len(body["tickets"]), flush=True)
    for name, rows in tables.items():
        publish(out / (name + ".csv"), content(rows), check)
    for name in ("rolls.csv", "coverage.csv"):
        publish(out / name, (source.HERE / name).read_bytes(), check)
    print("Tables", {k: len(z) for k, z in tables.items()}, flush=True)


def show(check=False, out=HERE):
    shell = (HERE / "comp.html.in").read_text()
    code = (HERE / "comp.js.in").read_text()
    for p in ("pool", *PRODUCTS):
        data = json.loads((out / filename(p)).read_bytes())
        for tab in ("compare", "report") if p == "pool" else ("report",):
            body = data
            if tab == "compare":
                body = {**data, "tickets": []}
                body["accounts"] = {
                    n: {
                        **v,
                        "periods": {
                            k: {f: q for f, q in z.items() if f not in ("fills", "rejected")}
                            for k, z in v["periods"].items()
                        },
                    }
                    for n, v in data["accounts"].items()
                }
            title = (
                ("生猪与组合表现" if tab == "compare" else "五品种交易账本") if p == "pool" else NAMES[p] + "独立账户"
            )
            dest = (tab + ".html") if p == "pool" else "products/" + p + "-report.html"
            page = (
                shell.replace("@@TITLE@@", title)
                .replace("@@TAB@@", tab)
                .replace("@@SCRIPT@@", code)
                .replace("@@DATA@@", serial(body))
            )
            require("@@" not in page, "TEMPLATE")
            publish(out / dest, page.encode(), check)
            print(dest, len(page), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    cli.add_argument("--part", choices=["data", "pages", "both"], default="both")
    cli.add_argument("--out", type=Path, default=HERE)
    a = cli.parse_args()
    if a.part != "pages":
        save_tables(a.check, a.out)
    if a.part != "data":
        show(a.check, a.out)
