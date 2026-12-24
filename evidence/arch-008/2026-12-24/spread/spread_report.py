"""Generate standalone, inspectable reports with no external dependencies."""

from __future__ import annotations
import argparse
import csv
from decimal import Decimal
from html import escape
import json

from spread_source import HERE, PRODUCTS, TIERS, DAYS, NAMES, START, prior, require, read, publish, src
from spread_collect import assemble
from spread_signals import RULE, DESIGN, KEYS, CASES, PEERS
from spread_account import WALK, calendar, operate, metrics
from spread_labels import EXIT, TITLE, CASELABEL, FAIL, LEVELS, weakest
from spread_analysis import locate
from spread_increments import DEST
from spread_eval import OUTPUT
from spread_stability import RESULT
from spread_exports import OVERVIEW
from swing_book import stamp

PAGES = HERE / "products"
TEMPLATE = HERE / "spread.html.in"
FIELDS = "trades net pct dd dd_pct winrate factor fee slip gross ex3 breach excess margin_call incomplete".split()


def basic(m):
    return {k: m[k] for k in FIELDS}


def mini(tag, v):
    a = v["metrics"]["base"]
    s = v["metrics"]["stress"]
    return dict(
        id=tag,
        key=v["key"],
        tier=v["tier"],
        base=basic(a),
        stress=basic(s),
        years=sum(u > 0 for u in a["annual"].values()),
        gate=v["gate"],
        low=weakest(v, "low"),
        adjusted=weakest(v, "corrected"),
    )


def weekly():
    with (HERE / "pp-history.csv").open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    days = sorted({r["截至"] for r in rows})
    out = {}
    for r in rows:
        k = "|".join(r[f] for f in ("组合", "成本", "聚丙烯预算"))
        pack = out.setdefault(k, dict(values=[], weeks=[]))
        pack["weeks"].append(r["截至"])
        vals = [int(Decimal(r[t]) * 100) for t in ("含浮动净额元", "日末最大回撤元", "累计手续费元", "累计滑点元")]
        pack["values"].append(vals[0])
        pack.update(
            net=vals[0], dd=vals[1], fees=vals[2] + vals[3], closed=int(r["累计平仓"]), breach=int(r["超限笔数"])
        )
    require(
        len(days) == 312
        and days[-1] == DAYS[-1]
        and len(out) == 8
        and all(item.pop("weeks") == days for item in out.values()),
        "PP_PANELS",
    )
    return dict(days=days, series=out)


def headline(p, stats):
    ids = prior.dates()[1][p]
    names = [s for s, _ in ids.values()]
    new = sum(a != b for a, b in zip(names, names[1:]))
    return dict(
        start=next(iter(ids)),
        contracts=len(set(names)),
        rolls=new,
        main=stats["main_5m"],
        secondary=stats["later_5m"],
        days=stats["main_days"],
        ready=stats["ready"],
        paired=stats["pair_ready"],
        term=stats["curve_ready"],
    )


def board(p, item, analysis):
    selected = analysis["selection"]
    reference = selected["ref"]
    highest = selected["net"]
    table = item["scores"]
    fixed = [row for k, row in table.items() if k != WALK]
    return dict(
        p=p,
        selection=selected,
        ref=mini(reference, table[reference]),
        high=mini(highest, table[highest]) if highest else None,
        walk=mini(WALK, table[WALK]),
        capacity=analysis["capacity"],
        steps={k: sum(int(row["gate"][k]) for row in fixed) for k in LEVELS},
        unique=analysis["different_curves"],
        positive=sum(row["metrics"]["base"]["net"] > 0 for row in fixed),
        stress=sum(min(row["metrics"][k]["net"] for k in ("base", "stress")) > 0 for row in fixed),
    )


def decision(archive, p, row, order):
    i, j, entry, path, nets = locate(archive, p, row, order)
    a, b, c, d = (sum(leg[k] for leg in path["costs"]) for k in (0, 1, 4, 5))
    daily = list(map(sum, path["marks"]))
    daily[0] -= a + c
    daily[-1] -= b + d
    require(sum(daily) == order[5], "INTRADAY_BALANCE")
    trace = [[stamp(t), low, stamp(u), high, stamp(last)] for t, low, u, high, last in path["trace"]]
    facts = archive[i]["markets"][p]["facts"]
    return dict(
        key=order[0],
        fromDay=i,
        toDay=j,
        months=entry["months"],
        side=entry["side"],
        start=stamp(path["start"]),
        end=stamp(path["end"]),
        why=EXIT[path["reason"]],
        gap=path["gap"],
        thin=path["thin"],
        risk=entry["risk"],
        reserve=entry["reserve"],
        margin=path["margin"],
        fee=a + b,
        slip=c + d,
        legs=nets,
        net=order[5],
        daily=daily,
        trace=trace,
        facts=[facts[tag] for tag in ("m1", "m5", "q", "am", "d20", "weekly")],
    )


def readings(p, archive, item, analysis, inc):
    shots = {}
    panel = calendar(archive, p)
    choices = item["choices"]
    policy = {}
    for year, data in choices.items():
        key = data["pick"]
        policy[int(year)] = (item["scores"][key]["key"], item["scores"][key]["tier"]) if key else None
    books = {}
    for tag, b in item["scores"].items():
        base = b["metrics"]["base"]
        detail = mini(tag, b)
        stress = (
            operate(panel, "stress", policy=policy) if tag == WALK else operate(panel, "stress", b["key"], b["tier"])
        )
        require(metrics(stress) == b["metrics"]["stress"], "STRESS_CURVE")
        cols = []
        for o in b["ledger"]:
            ref = o[0] + "/" + str(o[1] + b["offset"])
            if ref not in shots:
                shots[ref] = decision(archive, p, b, o)
            require(shots[ref]["net"] == o[5] and shots[ref]["risk"] <= o[4], "ORDER_KEY")
            cols.append([ref, o[3], o[4]])
        detail.update(
            curve=b["daily"],
            offset=b["offset"],
            pressure=[[i + b["offset"], v] for i, v in enumerate(stress.net) if v],
            cases={case: basic(m) for case, m in b["metrics"].items()},
            calendar=[
                [
                    year,
                    n,
                    base["annual"][year],
                    b["metrics"]["stress"]["annual"][year],
                    b["metrics"]["delay"]["annual"][year],
                    choices[year]["pick"] if tag == WALK else None,
                ]
                for year, n in sorted(base["counts"].items())
            ],
            counts=dict(base["stages"], signals=base["signals"], held=base["held"]),
            blocks=b["blocks"],
            orders=cols,
            impact=analysis["legs"].get(tag),
            increment=inc.get(tag),
        )
        books[tag] = detail
    return dict(
        p=p,
        selection=analysis["selection"],
        capacity=analysis["capacity"],
        choices=choices,
        books=books,
        shots=shots,
        days=DAYS,
    )


def confirmed_view(p, archive, scores, confirmation, main):
    """Rebuild both cash series from the original opportunities, including flat days."""
    from spread_analysis import reference
    from spread_stability import post, days252, CHECKS

    choices = confirmation["decisions"][p]
    filtered = {}
    windows = {}
    changes = {}
    for tag, old in scores.items():
        r = confirmation["accounts"][f"{p}/{tag}"]
        b = dict(
            key=old["key"],
            tier=old["tier"],
            offset=old["offset"],
            metrics=r["values"],
            ledger=r["ledger"],
            daily=r["daily"],
            blocks=r["blocks"],
            gate=r["gate"],
        )
        filtered[tag] = b
        begin = 0 if tag == WALK else 62 + 5 * (p == "DCE.lh")
        windows[tag] = {}
        changes[tag] = {}
        for case in CHECKS:
            ledger = post(archive, p, b, case, choices)
            require(not any(ledger.cash[:begin]), "CONFIRMED_WARMUP")
            windows[tag][case] = days252(DAYS[b["offset"] + begin :], ledger.cash[begin:])
            d = r["delta"][case]
            require(
                d["delta"]
                == d["added_net"] - d["displaced_net"]
                == b["metrics"][case]["net"] - old["metrics"][case]["net"],
                "CONFIRMED_CHANGE",
            )
            changes[tag][case] = {
                **{k: d[k] for k in ("kept", "added", "displaced", "delta", "added_net", "displaced_net")},
                "lower": min((v["corrected"] for v in r["delta_blocks"][case]), default=None),
            }
    item = {"scores": filtered, "choices": choices}
    info = dict(selection=reference(filtered), capacity={}, legs={})
    view = readings(p, archive, item, info, {})
    for key, fact in view["shots"].items():
        require(main["shots"].setdefault(key, fact) == fact, "IDENTICAL_ENTRY")
    view = {k: view[k] for k in ("selection", "choices", "books")}
    view["windows"] = windows
    for tag, delta in changes.items():
        view["books"][tag]["change"] = delta
    public = dict(
        choices=choices,
        results={k: mini(k, v) for k, v in filtered.items()},
        historical_reference=info["selection"],
        promotion_eligible=False,
    )
    return view, public


def html(data, title):
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    page = (
        TEMPLATE.read_text()
        .replace("@@TITLE@@", escape(title))
        .replace("@@PREFIX@@", "../" if data.get("p") else "")
        .replace("@@PAYLOAD@@", text.replace("<", r"\u003c"))
    )
    require(
        "@@" not in page and all(w not in page for w in ("https://", "http://", "fetch(", "XMLHttpRequest", "src=")),
        "OFFLINE_REPORT",
    )
    return page.encode()


def generate(archive, results, info, contrasts, coverage, stability, check=False):
    from spread_supplement import older, hog

    from spread_confirmation import TARGET
    from spread_confirm_inputs import inputs, confirm

    confirmation = read(TARGET)
    filtered = confirm(archive, inputs())[0]
    products = results["products"]
    shared = dict(
        names=NAMES,
        order=PRODUCTS,
        tiers=TIERS,
        capital=START,
        clocks=["1m", "5m", "15m", "60m", "D", "W"],
        coverage={p: headline(p, coverage[p]) for p in PRODUCTS},
        rules=DESIGN,
        titles=TITLE,
        families=RULE["families"],
        labels=CASELABEL,
        cases=CASES,
        keys=KEYS,
        peers=PEERS,
        profiles=RULE["profiles"],
        levels=LEVELS,
        fail=FAIL,
    )
    home = dict(
        **shared,
        p=None,
        markets={p: board(p, products[p], info[p]) for p in PRODUCTS},
        pp=weekly(),
        old=older(),
        hog=hog(),
        increments=contrasts["checks"],
    )
    pace = src.Pacer()
    for p in PRODUCTS:
        page = readings(p, archive, products[p], info[p], contrasts["rows"][p])
        page["windows"] = stability[p]
        page["confirmation"], public_alt = confirmed_view(p, filtered, products[p]["scores"], confirmation, page)
        home["markets"][p]["confirmed"] = public_alt["results"][WALK]
        publish(PAGES / (p + ".html"), html({**shared, **page}, NAMES[p] + " · 分档历史回测"), check)
        table = products[p]["scores"]
        public = dict(
            mode="pure_script",
            scope=[shared["coverage"][p]["start"], DAYS[-1]],
            capital_fen=START,
            product=p,
            promotion_eligible=False,
            source="TqSdk 3.10.2",
            coverage=shared["coverage"][p],
            costs="See METHOD.md",
            choices=products[p]["choices"],
            confirmation=public_alt,
            historical_reference=info[p]["selection"],
            results={k: mini(k, v) for k, v in table.items()},
        )
        publish(PAGES / (p + "-result.json"), public, check)
        pace.pace()
    publish(HERE / "report.html", html(home, "十品种期货策略与风险预算"), check)


def run(check=False):
    generate(
        assemble(True),
        read(OUTPUT),
        read(OVERVIEW),
        read(DEST),
        read(HERE / "collection.json")["coverage"],
        read(RESULT)["results"],
        check,
    )
    print("Verified" if check else "Produced", 1 + len(PRODUCTS), "reports")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
