"""Use the identical fill inspector for the secondary grid, with four selectors and an overlap table."""

from __future__ import annotations

import argparse

from protect_rules import HERE, DAYS, NAMES, RUNTIME, read, require, publish, src, prior
from protect_source import INDEX
from protect_book import panel, FIVE
from protect_cross import SCOPE, STORE, ATTR, PLAN, FAMILY, STARTS, BOTH, HOG, IDEAS
from protect_diagnostics import revised_panel, detail
from protect_dependence import OUTPUT
from protect_report import TEMPLATE, Records, page, pack, view
from protect_labels import FAIL, LABELS, FLOW, CASES, SEATS, overview


def template():
    main = TEMPLATE.read_text()
    changes = [
        ('<div id="quick"></div>', '<div id="quick"></div>\n' + (HERE / "cross-panel.html.in").read_text()),
        ("function update(){", (HERE / "cross-panel.js.in").read_text() + "\nfunction update(){"),
        ("trades();sensitivities();", "trades();sensitivities();exploration();"),
        ("原规则与本轮主方案逐一移除品种后重放", "每个组合逐一移除品种后重放"),
        ("组内下界按 178 项修正", "组内下界按 316 项修正"),
    ]
    for old, new in changes:
        require(main.count(old) == 1, "PANEL_SECTION")
        main = main.replace(old, new)
    return main


def overlap(a, groups):
    return dict(
        size=len(a["members"]),
        common=len(a["common"]),
        cash=sum(a["net"].values()),
        hog=a["net"][HOG],
        records={
            n: dict(
                positive=w["positive"],
                low=w["rows"][w["worst"]]["net"],
                july=w["rows"][w["july"]]["net"],
                tail=w["rows"][w["july"]]["tail"],
            )
            for n, w in a["members"].items()
        },
        groups=groups,
    )


def produce():
    x = panel()
    tariffs = revised_panel(x)
    coverage = read(INDEX)["coverage"]
    extra = read(ATTR)
    dependencies = read(OUTPUT)
    results = read(STORE)["accounts"]
    shared = {
        str(y) + "_" + c: overlap(dependencies[str(y)][c], extra[str(y)][c]["groups"]) for y in STARTS for c in BOTH
    }
    views = {}
    records = Records()
    pace = src.Pacer()
    for n, spec in SCOPE.items():
        v = results[n]
        periods = {}
        for y in STARTS:
            for c in BOTH:
                a = extra[str(y)][c]["details"][n]
                more = detail(x, tariffs, spec, y, c, v["metrics" if y == 2021 else "recent"])
                skips = a["skips"]
                more["omit"] = dict(
                    clean=skips["clean"],
                    steady=skips["all_years"],
                    low=skips["minimum"],
                    exbest=skips["replayed"]["net"],
                )
                more["without"] = {
                    q: dict(net=t["without"], substitution=t["replacement"]) for q, t in a["parts"].items()
                }
                periods[str(y) + "_" + c] = view(x, spec, records, v, y, c, more)
                pace.pace()
        g = v["gate"]
        description = "、".join(NAMES[p] + " " + key + "（" + IDEAS[p][key][0] + "）" for p, key, _ in spec.rules)
        title = " · ".join((n.split("-")[0], n.split("-")[1], n.split("-")[2], SEATS[n.split("-")[-1]]))
        views[n] = dict(
            name=title,
            limit="0.50%",
            definition=description + "。每种最多一手，聚丙烯单笔上限 0.15%，其他单笔 0.50%。",
            rules=spec.rules,
            slots=spec.slots,
            opposite=spec.opposite,
            tier=spec.tier,
            economic=g["cost_and_tail"],
            full=g["full"],
            failed=[FAIL[k] for k in g["failed"]],
            periods=periods,
        )
    details = overview()
    for p, r in details.items():
        r["coverage"] = coverage[p]
    group = dict(
        order=list(SCOPE),
        ledger=records.entries,
        views=views,
        primary=PLAN["probe"],
        contrasts={str(y): {} for y in STARTS},
    )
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
        groups=[FIVE],
        names={**LABELS, FIVE: "五品种交叉对照"},
        labels=CASES,
        flow=FLOW,
        families=dict(accounts=FAMILY),
        market=details,
        data={FIVE: group},
        secondary=shared,
        default=FIVE,
        probe=PLAN["probe"],
    )


def run(check=False, preview=False):
    root = RUNTIME / "html" if preview else HERE
    html = template()
    body = produce()
    page(html, root / "cross.html", "五品种交叉对照", body, check)
    publish(root / "cross-result.json", (pack(body) + "\n").encode(), check)
    print("Interactive sensitivity", len(SCOPE), len(body["data"][FIVE]["ledger"]), flush=True)


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    g = args.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true")
    g.add_argument("--preview", action="store_true")
    cfg = args.parse_args()
    run(cfg.check, cfg.preview)
