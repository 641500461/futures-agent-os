"""Standalone, local reports. Ship only derived metrics and cash entries, no external scripts or services."""

from __future__ import annotations

import argparse
from market_scope import PRODUCTS, NAMES, HERE, prior, read, publish, require
from specialized_rules import studies, CONTROLS
from specialized_tables import KINDS, FAIL, NAMES_CASE, lowest
from specialized_eval import TARGET

KEYS = "net gross fee slip trades winrate factor dd dd_pct worst pct breach annual counts ex3 overnights overnight_trades peak_margin margin_call incomplete".split()


def select(obj, names):
    return {k: obj[k] for k in names}


def model(p, raw):
    product = read(HERE / "products" / (p + "-result.json"))["data"]
    out = select(
        product,
        "first front rolls effective tick mult rate shock trend range_share medians signals profile display".split(),
    )
    out.update(name=NAMES[p], coverage=select(product["coverage"], ("main_days", "later_days", "ready", "curve_ready")))
    rows = {}
    for study in studies(p):
        k = study.key
        original = product["rules"][k]
        funded = original["budget"]
        primary = funded["measures"]
        a = primary["metrics"]["base"]
        one = original["one"]["measures"]["metrics"]["base"]
        check = original["opportunity"]
        five = funded["smaller"]
        m = select(a, KEYS)
        m["cases"] = {
            name: [v["trades"], v["net"], v["dd"], v["breach"], v["incomplete"]]
            for name, v in primary["metrics"].items()
        }
        m["confirm"] = {name: [v["new_fills"], v["net"], v["breach"], v["incomplete"]] for name, v in five.items()}
        m["thresholds"] = [lowest(primary["bounds"], key) for key in ("low", "corrected", "joint")]
        m["one"] = select(one, ("trades", "net", "over_cap", "breach"))
        m["fail"] = primary["test"]["failed"]
        m["pass"] = primary["test"]["strong"]
        m["before"] = primary["test"]["pre"]
        m["grade"] = funded["grade"]
        m["title"] = study.title
        m["period"] = study.days
        m["kind"] = KINDS[study.kind]
        m["memo"] = study.memo
        m["peer"] = study.peer
        m["account"] = check["account"]
        m["retry"] = check["retry"]
        m["five_retry"] = check["five_retry"]
        m["ledger"] = original["ledger"]
        require(sum(sum(t[10]) for t in m["ledger"]) == a["net"], "DASHBOARD_CASH")
        rows[k] = m
    walk = product["walk"]
    out.update(
        rules=rows,
        walk=dict(
            choices=walk["policy"],
            base=walk["metrics"]["base"]["annual"],
            stress=walk["metrics"]["stress"]["annual"],
            combined=walk["metrics"]["combined"]["annual"],
        ),
    )
    if p in CONTROLS:
        control = raw["controls"][p]["metrics"]
        out["control"] = dict(
            title=CONTROLS[p].title,
            trades=control["base"]["trades"],
            net=control["base"]["net"],
            stress=control["stress"]["net"],
        )
    return out


def build(check=False):
    raw = read(TARGET)
    modelled = {p: model(p, raw) for p in PRODUCTS}
    template = (HERE / "specialized.html.in").read_text()
    for code in (None, *PRODUCTS):
        items = {code: modelled[code]} if code else modelled
        root = "../" if code else ""
        title = NAMES[code] + "策略复核" if code else "十品种策略复核"
        payload = dict(products=items, days=prior.dates()[0], fail=FAIL, variants=NAMES_CASE, root=root)
        data = prior.encode(payload).decode().replace("<", r"\u003c")
        html = template.replace("@@ROOT@@", root).replace("@@TITLE@@", title).replace("@@DATA@@", data)
        require("@@" not in html and "https://" not in html and "fetch(" not in html, "EXTERNAL_REPORT")
        name = "report.html" if not code else f"products/{code}.html"
        publish(HERE / name, html.encode(), check)
        print(name, len(html.encode()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    build(parser.parse_args().check)
