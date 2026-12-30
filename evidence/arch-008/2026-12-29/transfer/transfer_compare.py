"""Offline comparison data. Retain each parent, cash cost, flat start and failed result explicitly."""

from __future__ import annotations
import argparse
from transfer_rules import (
    HERE,
    DAYS,
    BOTH,
    STARTS,
    TIMES,
    WINDOWS,
    PRIMARY,
    PRODUCTS,
    TARGET,
    TRIPLE,
    PARENTS,
    COPPER,
    CU,
    HOG,
    SPECS,
    with_copper,
    read,
    publish,
    require,
)
from transfer_labels import group, title, FILTER, NICK
from transfer_eval import RESULT, PAIR, CASH
from transfer_audit import AUDIT, EXITS
from transfer_influence import OUTPUT as INFLUENCE, SHOCKS
from transfer_precision import OUTPUT as PRECISION
from transfer_windows import OUTPUT as ROLL
from transfer_misses import OUTPUT as MISSED
from transfer_calendar import OUTPUT as NEXT, OIL_TESTS
from transfer_mixed import OUTPUT as MIXED
from protect_report import page, pack
from protect_labels import CASES
from swing_book import stamp

INDEX = HERE / "compare.html"
OUTPUT = HERE / "compare-result.json"
HOG_CHOICES = (TRIPLE, TARGET, *WINDOWS[8:11])
FOCUS = tuple(
    dict.fromkeys((*WINDOWS, *[PRIMARY[p] for p in PRODUCTS], *[with_copper(n, k) for n in PARENTS for k in COPPER]))
)
METRICS = (
    "net",
    "gross",
    "fee",
    "slip",
    "dd",
    "dd_pct",
    "pct",
    "factor",
    "trades",
    "winrate",
    "annual",
    "after_both",
    "breach",
    "ex3",
    "after_year",
    "best_year",
)


def subset(v, keys):
    return {k: v[k] for k in keys}


def one(a, ledger, w, errs, precise, mode, y, c, n):
    stats = ledger["scores"][n]
    m = stats[c]
    d = ledger["daily"][n][c]
    bound = a[mode][c]
    mval = errs.get(n, {})
    v = dict(
        **subset(m, METRICS),
        cost_gate=a["gate"]["cost_and_tail"],
        full=a["gate"]["full"],
        limit=min((t["corrected"] for t in bound), default=None),
        wide=min((t["joint"] for t in bound), default=None),
        timing=[stats[q]["net"] for q in TIMES],
        precision=precise[n][y][c]["family"] if n in precise else None,
    )
    if n in WINDOWS:
        v.update(daily=d["net"], window=w[n][c]["summary"])
        r = mval["rows"]
        v["miss"] = dict(
            count=len(r),
            positive=mval["positive"],
            positive_tail=mval["positive_tail"],
            low=mval["worst_net"],
            tail=mval["worst_tail"],
            day=r[mval["worst"]]["when"],
            tail_day=r[mval["tail_worst"]]["when"],
        )
    return v


def compose(y, c, books, table, misses, audit, exits, delta, details, windows, numeric):
    mode = "bounds" if y == "2021" else "recent_bounds"
    ledger = table[y]
    panels = {n: one(books[n], ledger, windows, misses[y]["stress"], numeric, mode, y, c, n) for n in FOCUS}
    metrics = audit[y][c]
    seg = details[y]["segments"][c]
    shocks = details[y]["exclusions"][c]
    oil = {}
    for n in OIL_TESTS:
        a = n.replace("YT", "YC")
        key = a + ">" + n
        q = exits[y][c][key]
        check = delta[y][key][c]
        require(q["total"] == panels[n]["net"] - panels[a]["net"] == check["delta"], "OIL_PANEL")
        oil[n] = dict(
            before=a,
            **q,
            annual=check["annual"],
            effect=seg[key],
            times=[p - r for r, p in zip(panels[a]["timing"], panels[n]["timing"], strict=True)],
        )
        for t in q["rows"]:
            t["at"] = stamp(t["entry"])
    levels = {}
    for n in HOG_CHOICES[1:]:
        q = metrics[n]
        v = q["without"][HOG]
        require(v["net"] == panels[TRIPLE]["net"], "HOG_BASE")
        levels[n] = dict(
            **subset(v, ("actual", "contribution", "substitution")),
            **subset(q["hog"], ("remaining", "inactive", "positive")),
            monthly=q["help"]["months"],
            fills=q["components"][HOG]["trades"],
        )
    copper = {}
    for parent in PARENTS:
        for k in COPPER:
            n = with_copper(parent, k)
            name = parent + ">" + n
            d = delta[y][name][c]
            m = metrics[n]
            v = m["without"][CU]
            omission = misses[y]["stress"][n]["copper"]
            gap = shocks[n]
            require(
                gap["original"] == v["actual"] == d["delta"] == panels[n]["net"] - panels[parent]["net"], "CU_PANEL"
            )
            copper[n] = dict(
                parent=parent,
                label=k,
                **subset(v, ("actual", "contribution", "substitution")),
                fills=m["components"].get(CU, {}).get("trades", 0),
                annual=d["annual"],
                effect=seg[name],
                ex3=d["ex3"],
                dd=d["dd"],
                miss=omission,
                both=gap["both"]["delta"],
                bound=min((b["corrected"] for b in d["bounds"]), default=None),
                times=[p - r for r, p in zip(panels[parent]["timing"], panels[n]["timing"], strict=True)],
            )
    return dict(
        books=panels,
        oil=oil,
        levels=levels,
        copper=copper,
        nominal=sum(bool(a[mode][c]) and min(q["corrected"] for q in a[mode][c]) > 0 for a in books.values()),
        sample=sum(
            bool(books[n][mode][c]) and min(t["corrected"] for t in books[n][mode][c]) > 0
            for n in numeric
            if n in books
        ),
        more=sum(v[y][c]["family"] == "below" for n, v in numeric.items() if n in books),
        wide=sum(v[y][c]["wide"] == "below" for n, v in numeric.items() if n in books),
    )


def calendar(data):
    return {
        yr: dict(
            start=v["start"],
            end=v["end"],
            before=v["training_end"],
            items={
                k: dict(
                    **u,
                    values={c: z[k][u["leader"]]["delta"] if u["leader"] else 0 for c, z in v["test"].items()},
                    strict_values={c: z[k][u["strict"]]["delta"] if u["strict"] else 0 for c, z in v["test"].items()},
                )
                for k, u in v["picks"].items()
            },
        )
        for yr, v in data.items()
    }


def produce():
    books = read(RESULT)["accounts"]
    inputs = [read(path) for path in (CASH, MISSED, AUDIT, EXITS, PAIR, INFLUENCE, ROLL, PRECISION)]
    results = {str(y): {c: compose(str(y), c, books, *inputs) for c in BOTH} for y in STARTS}
    mixed = read(MIXED)
    active = {y: {mode: subset(v, ("changes", "summary")) for mode, v in modes.items()} for y, modes in mixed.items()}
    return dict(
        mode="pure_script",
        promotion=False,
        authority="research_only",
        money="integer fen",
        schedule_change=False,
        first=DAYS[0],
        last=DAYS[-1],
        epoch=results,
        dates=DAYS,
        labels=CASES,
        calendar=calendar(read(NEXT)),
        mixed=active,
        hog=HOG_CHOICES,
        parents=PARENTS,
        oil=OIL_TESTS,
        times=TIMES,
        products=PRODUCTS,
        singles={p: PRIMARY[p] for p in PRODUCTS},
        decks=WINDOWS,
        allCu=list(COPPER),
        filters={**FILTER, "CA": "全部相对止损", "CFS": "固定止损对照"},
        names=NICK,
        titles={n: title(n) for n in FOCUS},
        groups={n: group(SPECS[n]) for n in FOCUS},
        shocks=SHOCKS,
        count=len(books),
        passed=sum(v["gate"]["full"] for v in books.values()),
        costs=sum(v["gate"]["cost_and_tail"] for v in books.values()),
        tested=sum(n in books for n in inputs[-1]),
    )


def evaluate(check=False):
    payload = produce()
    page(
        (HERE / "compare.html.in").read_text(encoding="utf-8"), INDEX, "单仓组合研究 · 豆油、生猪与沪铜", payload, check
    )
    publish(OUTPUT, (pack(payload) + "\n").encode(), check)
    print("Interactive summary", len(FOCUS), "detailed books", len(payload["calendar"]), "annual reviews", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    evaluate(p.parse_args().check)
