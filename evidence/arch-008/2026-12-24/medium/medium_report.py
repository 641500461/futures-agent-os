"""Embed dated, local results. Only presentation data enter the standalone pages."""

from __future__ import annotations
import argparse
import json
from medium_source import HERE, YEARS, START, PRODUCTS, STOPS, IDEAS, DAYS, CASES, INDEX, read, publish, require
from medium_labels import SCENARIOS, REASONS, MARKETS, TYPES, REGIMES, EXITS, title, words, point
from medium_eval import results
from medium_pairs import FILE as PAIRED, LABELS as DIAGNOSTICS
from medium_exports import WATCH, WATCH_FILE

PUBLIC = "net gross fee slip trades winrate factor pct dd dd_pct ex3 breach over_cap".split()


def display(m):
    return {k: m[k] for k in PUBLIC}


def pack(key, b):
    a = b["metrics"]["base"]
    p, k, h = (b[f] for f in ("product", "idea", "stop"))
    g = b.get("gate")
    y = list(sorted(a["annual"]))

    def chosen(d):
        if g:
            return ""
        value = b["choices"][d]
        if not value:
            return "空仓"
        _, rule, protect = value.split("/")
        return title(p, rule) + " · " + TYPES[protect]

    dates = [
        dict(
            year=d,
            selected=chosen(d),
            net=a["annual"][d],
            n=a["counts"][d],
            stress=b["metrics"]["stress"]["annual"][d],
            delay=b["metrics"]["delay"]["annual"][d],
        )
        for d in y
    ]
    fills = []
    for t in b["orders"]:
        fills.append(
            [
                t["contract"],
                t["side"],
                point(t["entry"]),
                point(t["exit"]),
                EXITS[t["why"]],
                REGIMES[t["regime"]],
                t["risk"],
                t["cap"],
                t["gross"],
                t["fee_in"] + t["fee_out"],
                t["slip_in"] + t["slip_out"],
                t["begin"],
                t["pnl"],
                t["gap"],
                t["before"],
                title(t["p"], t["rule"]),
                TYPES[t["stop"]],
                t["reserve"],
            ]
        )
    info = dict(
        key=key,
        k=k,
        h=h,
        label=title(p, k),
        protect=TYPES[h],
        text=words(p, k),
        start=INDEX[a["first"]],
        summary=display(a),
        counts=a["stages"],
        years=dates,
        series=b["curves"],
        sensitivity=[
            [
                SCENARIOS[c],
                b["metrics"][c]["net"],
                b["metrics"][c]["trades"],
                b["metrics"][c]["dd"],
                b["metrics"][c]["ex3"],
                b["metrics"][c]["breach"],
            ]
            for c in CASES
        ],
        gate="完整通过" if g and g["strong"] else "未通过" if g else "逐年对照",
        reasons=[REASONS[m] for m in g["failed"]] if g else [],
        bounds=[[v["width"], v["low"], v["corrected"], v["joint"]] for v in b.get("bounds", [])],
        fills=fills,
    )
    if g:
        info["clocks"] = [[k1, display(m["base"]), m["stress"]["net"]] for k1, m in b["controls"].items()]
        info["matched"] = b["matched"]
    return info


def prefer(items):
    # Sort on all cases in the archive for presentation alone. Never use it in year selection.
    def score(v):
        m = v["metrics"]
        a = m["base"]
        return (
            v["gate"]["strong"],
            v["gate"]["economic"],
            a["trades"] >= 30,
            a["trades"] > 0,
            min(a["ex3"], m["stress"]["net"], m["delay"]["net"]),
            a["net"],
        )

    live = [v for v in items if v["metrics"]["base"]["trades"]]
    return max(live, key=score) if live else items[0]


def total(items):
    return dict(
        tested=len(items),
        active=sum(b["metrics"]["base"]["trades"] > 0 for b in items),
        positive=sum(b["metrics"]["base"]["net"] > 0 for b in items),
        stress=sum(b["metrics"]["stress"]["net"] > 0 for b in items),
        durable=sum(b["metrics"]["stress"]["ex3"] > 0 for b in items),
        passed=sum(b["gate"]["strong"] for b in items),
    )


def pp_combination():
    r = read(HERE / "pp-review.json.gz")
    require(r["post_selection"] and not r["eligible"], "PP_POST")
    v = r["view"]
    m = r["metrics"]
    a = m["base"]
    f = v["counts"]
    parent = r["details"]["base"]["incumbent"]
    earlier = read(HERE / "overlap.json.gz")
    c = earlier["comparisons"]["15/base/three"]
    dates = [
        dict(
            year=y,
            net=a["annual"][y],
            n=a["counts"][y],
            selected="",
            stress=m["stress"]["annual"][y],
            delay=m["delay"]["annual"][y],
            before=parent["annual"][y],
        )
        for y in sorted(a["annual"])
    ]
    return dict(
        key="DCE.pp/post",
        k="post",
        h="post",
        label="原回摆优先，空仓再试周边沿",
        protect="各用原保护",
        text="聚丙烯独立账户。原来的区间回摆优先。没有持仓和优先候选时，在周初尝试周边沿回摆。原规则未成交当天不补单。此组合在看过研究结果后提出。",
        start=0,
        summary=display(a),
        counts={**f, "conflicts": f.get("competing", 0)},
        years=dates,
        series=v["series"],
        fills=v["fills"],
        reasons=[REASONS[k] for k in r["screen"]["failed"]],
        gate="事后对照 · 未通过完整检验",
        bounds=[[t["base"][k] for k in ("width", "low", "corrected", "joint")] for t in r["limits"]],
        sensitivity=[
            [SCENARIOS[k], m[k]["net"], m[k]["trades"], m[k]["dd"], m[k]["ex3"], m[k]["breach"]] for k in CASES
        ],
        references=dict(
            original=parent["net"],
            fade=earlier["timing"]["1/base"]["net"],
            common=c["original"]["net"],
            changed=c["alternative"]["net"],
            diff=c["increment"]["net"],
        ),
        phase=[
            [
                k,
                earlier["timing"][f"{k}/base"]["trades"],
                earlier["timing"][f"{k}/base"]["net"],
                earlier["timing"][f"{k}/base"]["ex3"],
                earlier["timing"][f"{k}/stress"]["net"],
            ]
            for k in range(1, 6)
        ],
    )


def market(p, results):
    selected = [results["primary"]["/".join((p, k, h))] for k in IDEAS for h in STOPS]
    preferred = prefer(selected)
    data = [pack("/".join((p, v["idea"], v["stop"])), v) for v in selected]
    if p != "all":
        data.append(pack(p + "/annual", results["annual"][p]))
    if p == "DCE.pp":
        data.append(pp_combination())
    return dict(
        p=p, label=MARKETS[p], totals=total(selected), items=data, idea=preferred["idea"], stop=preferred["stop"]
    )


def context():
    watches = read(WATCH_FILE)
    items = []
    for key, name in WATCH.items():
        x = []
        for case in ("base", "stress"):
            a = watches["aligned"][case][key]["metric"]
            b = watches["avoid"][case][key]["metric"]
            x.extend([a["net"], b["net"], a["trades"], b["trades"]])
        items.append([name, *x])
    paired = []
    for key, book in read(PAIRED).items():
        rule, stop = key.split("/")
        a = book["base"]["stats"]
        paired.append(
            [
                DIAGNOSTICS[rule],
                TYPES[stop],
                a["episodes"],
                a["single"],
                a["net"],
                a["tail"],
                book["stress"]["stats"]["net"],
                a["ex3"],
            ]
        )
    return dict(watches=items, pairs=paired)


def render(result, template, extra=None):
    name = "中期策略与换手成本" if extra else result[0]["label"] + " · 中期策略"
    value = dict(markets=result, days=DAYS, capital=START, years=YEARS, extra=extra)
    body = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    doc = template.replace("@@TITLE@@", name).replace("@@ROOT@@", "" if extra else "../").replace("@@PAYLOAD@@", body)
    require("@@" not in doc, "TEMPLATE")
    return doc.encode()


def pages(check=False):
    data = results()
    template = (HERE / "medium.html.in").read_text(encoding="utf-8")
    markets = [market(p, data) for p in (*PRODUCTS, "all")]
    for m in markets:
        publish(
            HERE / "products" / (m["p"] + "-result.json"),
            (json.dumps(m, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode(),
            check,
        )
        if m["p"] != "all":
            publish(HERE / "products" / (m["p"] + ".html"), render([m], template), check)
    extra = context()
    extra["totals"] = total(list(data["primary"].values()))
    publish(HERE / "report.html", render(markets, template, extra), check)
    print("pages", len(markets), "selectable", sum(len(m["items"]) for m in markets))


if __name__ == "__main__":
    cmd = argparse.ArgumentParser()
    cmd.add_argument("--check", action="store_true")
    pages(cmd.parse_args().check)
