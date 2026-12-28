"""Standalone cash, funding, rule contrasts and minute-level audit views. No network, models or live actions."""

from __future__ import annotations
import argparse
from balance_rules import (
    HERE,
    PREVIOUS,
    DAYS,
    NAMES,
    PRODUCTS,
    SPECS,
    BOTH,
    STARTS,
    FAMILY,
    CONTRASTS,
    SCENARIOS,
    read,
    publish,
    require,
    prior,
    src,
    build,
)
from balance_labels import group, title, explanation, NICK, FEATURED, GROUPS
from balance_eval import CASH, RESULT, PAIR
from balance_diagnostics import AUDIT
from balance_misses import OUTPUT as MISS
from protect_book import operate
from protect_diagnostics import fill_change
from protect_labels import CASES, FLOW, FAIL, overview
from protect_report import Records, view, compact, page, pack, payload as single

TEMPLATE = HERE / "balance.html.in"


def appendix(x, spec, y, c, v, a, z, miss):
    d = {k: a[k] for k in ("annual", "tariff", "overall", "without", "same_entries")}
    if len(spec.rules) > 1:
        d["components"] = a["components"]
    d["journey"] = {k: t for k, t in z.items() if k != "months"}
    d["trimmed"] = {k: v[k]["after_both"] for k in SCENARIOS}
    case = "through_" + c
    b = operate(x, spec, c, first=int(y))
    other = operate(x, spec, case, first=int(y))
    d["challenge"] = {case: fill_change(b, other)}
    require(other.metric["net"] == v[case]["net"], "REPORT_EXECUTION")
    if a["pair"]:
        d["pair"] = {k: {key: val for key, val in m.items() if key != "months_list"} for k, m in a["pair"].items()}
    if miss:
        d["miss"] = {k: t for k, t in miss.items() if k != "rows"}
        d["miss"].update(count=len(miss["rows"]), event=miss["rows"][miss["tail_worst"]])
    if "omit" in a:
        t = a["omit"]
        d["omit"] = {k: t[k] for k in ("minimum", "maximum", "profitable", "delivery", "replayed")}
    return d


def panel(p, x, ledgers, pace):
    results, audit, cash, pairs, miss = ledgers
    order = [n for n, s in SPECS.items() if group(s) == p]
    r = Records()
    views = {}
    for n in order:
        spec = SPECS[n]
        v = results["accounts"][n]
        periods = {}
        for year in STARTS:
            y = str(year)
            for c in BOTH:
                h = appendix(
                    x,
                    spec,
                    y,
                    c,
                    cash[y]["scores"][n],
                    audit[y][c][n],
                    cash[y]["daily"][n][c]["journey"],
                    miss[y][c].get(n),
                )
                periods[y + "_" + c] = view(x, spec, r, v, year, c, h)
        g = v["gate"]
        views[n] = dict(
            name=title(n),
            limit=f"{spec.tier / 10000:.2f}%",
            definition=explanation(spec),
            rules=spec.rules,
            slots=spec.slots,
            opposite=spec.opposite,
            tier=spec.tier,
            economic=g["cost_and_tail"],
            full=g["full"],
            failed=[FAIL[k] for k in g["failed"]],
            periods=periods,
        )
        pace.pace()
    for f in r.entries:
        f["buffer"] = f["risk"] - f["distance"] - f["band"] - f["friction"]
        require(f["buffer"] in (0, f["gap95"], max(0, f["gap95"] - f["distance"])), "FUNDING_BUFFER")
    contrasts = {}
    for y, items in pairs.items():
        group_pairs = contrasts[y] = {}
        for v in items.values():
            if v["to"] in order:
                name = v["from"] + "_" + v["to"]
                group_pairs[name] = {
                    c: [v[c][k] for k in ("delta", "gross", "costs", "dd")] + compact(v[c]["bounds"]) for c in BOTH
                }
    return dict(order=order, ledger=r.entries, views=views, primary=FEATURED[p], contrasts=contrasts)


def produce():
    x, _ = build()
    pace = src.Pacer()
    ledgers = tuple(read(v) for v in (RESULT, AUDIT, CASH, PAIR, MISS))
    data = {p: panel(p, x, ledgers, pace) for p in GROUPS}
    require(
        all(sum(len(t["contrasts"][str(y)]) for t in data.values()) * 2 == CONTRASTS for y in STARTS), "REPORTED_PAIRS"
    )
    market = overview()
    cov = read(PREVIOUS / "collection.json")["coverage"]
    for p, u in market.items():
        u.update(coverage=cov[p])
    return dict(
        mode="pure_script",
        promotion=False,
        money="integer fen",
        authority="research_only",
        schedule_change=False,
        first=DAYS[0],
        last=DAYS[-1],
        days=DAYS,
        funds=prior.START,
        groups=GROUPS,
        names=NICK,
        labels=CASES,
        flow=FLOW,
        families=dict(accounts=FAMILY, comparisons=CONTRASTS),
        market=market,
        data=data,
    )


def evaluate(check=False):
    template = TEMPLATE.read_text(encoding="utf-8")
    body = produce()
    for p in [*PRODUCTS, None]:
        folder = HERE / "products" if p else HERE
        label = NAMES[p] + " · 交易复核" if p else "四品种与五品种单仓对照"
        dest = folder / (p + "-report.html" if p else "report.html")
        data = single(body, p) if p else {**body, "default": "four"}
        page(template, dest, label, data, check)
        publish(folder / ((p or "overview") + "-result.json"), (pack(data) + "\n").encode("utf-8"), check)
        print(
            dest.name,
            len(data["data"]),
            sum(len(z["ledger"]) for z in data["data"].values()),
            "distinct paths",
            flush=True,
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
