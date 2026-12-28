"""Post-hoc directional attribution with chronological re-entry. No changes to any screening decision."""

from __future__ import annotations

import argparse
from five_rules import HERE, PRODUCTS, YEARS, DAYS, read, publish, require, src
from five_book import Panel, accounts, policy, panel, verified_history, operate, measure, TRAIN_CASES
from five_eval import RESULT, BOTH
from five_fragility import lost
from five_labels import amount, content, meta

PLAN = read(HERE / "direction-check.json")
OUT = HERE / "direction-check.json.gz"
TAGS = {"both": "原双向", "long": "只做多", "short": "只做空", "yearly": "逐年按以往加压净额择向"}


def preference(long, short):
    if max(long, short) <= 0 or long == short:
        return 0
    return 1 if long > short else -1


def restrictions(x, p, name):
    """Construct masks solely from the authorized rule and direction available at its signal."""
    key = name.split("-")[0]
    origins = {1: set(), -1: set()}
    for d, items in zip(x.days, x.signals[p], strict=True):
        if items and key in items:
            origins[items[key]["side"]].add((d, p))
    require(origins[1].isdisjoint(origins[-1]), "SINGLE_DIRECTION")
    return {1: frozenset(origins[-1]), -1: frozenset(origins[1])}


def year_choice(y):
    return {k: preference(v["long"], v["short"]) for k, v in y.items()}


def training(x, p, q, subsets):
    values = {}
    for y in YEARS[2:]:
        end = next(i for i, d in enumerate(x.days) if d.startswith(str(y)))
        # Earlier years always finish flat. Supply neither later panels nor later exclusion dates.
        z = Panel(x.days[:end], {p: x.signals[p][:end]})
        require(z.days[-1][:4] == str(y - 1) and len(z.days) == sum(d[:4] < str(y) for d in DAYS), "EARLIER_ONLY")
        v = values[y] = dict(through=z.days[-1])
        for s, label in ((1, "long"), (-1, "short")):
            mask = frozenset((d, t) for d, t in subsets[s] if d <= z.days[-1])
            b = operate(z, q, "stress", exclude=mask)
            require(all(t.side == s for t in b.orders), "TRAINING_SIDE")
            v[label] = b.metric["net"]
    return values


def merged(subsets, chosen):
    require(set(chosen) == set(YEARS[2:]), "DIRECTION_YEARS")
    return frozenset(
        (day, p)
        for sign, rejected in subsets.items()
        for day, p in rejected
        if day[:4] >= "2023" and chosen[int(day[:4])] in (0, sign)
    )


def outcome(b):
    m = measure(b, True)
    return dict(
        **{
            k: m[k]
            for k in (
                "net",
                "trades",
                "breach",
                "annual",
                "ex3",
                "after_both",
                "dd",
                "slip",
                "fee",
                "long_net",
                "short_net",
                "counts",
                "margin_call",
                "over_cap",
            )
        },
        weakest=m["rolling"]["weakest"],
        remove_annual=m["net"] - sum(lost(b).values()),
    )


def collect(x, p, n, ref):
    q = policy(p, n)
    masks = restrictions(x, p, n)
    years = training(x, p, q, masks)
    chosen = year_choice(years)
    all_masks = dict(both=frozenset(), long=masks[1], short=masks[-1], yearly=merged(masks, chosen))
    history = {}
    for start in (2021, 2023):
        window = history[str(start)] = {}
        for tag, banned in all_masks.items():
            if start == 2021 and tag == "yearly":
                continue
            cases = window[tag] = {}
            for c in TRAIN_CASES:
                b = operate(x, q, c, first=start, exclude=banned)
                m = cases[c] = outcome(b)
                if tag == "both" and (start == 2021 or c in BOTH):
                    original = ref["metrics" if start == 2021 else "recent"][c]
                    require(
                        all(original[k] == m[k] for k in ("net", "annual", "trades", "dd", "breach", "fee", "slip")),
                        "MATCH_BOTH",
                    )
                if tag == "yearly":
                    require(all(t.side == chosen[int(b.days[t.begin][:4])] for t in b.orders), "FROZEN_SIGN")
                if tag in ("long", "short"):
                    require(all(t.side == (1 if tag == "long" else -1) for t in b.orders), "SIGN_FILTER")
                if tag in ("long", "short") and start == 2021 and c == "stress":
                    require(
                        all(
                            sum(v for year, v in m["annual"].items() if int(year) < y) == z[tag]
                            for y, z in years.items()
                        ),
                        "CLOSED_PREFIX",
                    )
    return dict(years=years, chosen=chosen, history=history)


def rows(p, n, item):
    for first, window in item["history"].items():
        for tag, cases in window.items():
            a, s = cases["base"], cases["stress"]
            prior = window["both"]["stress"]
            attributed = prior[tag + "_net"] if tag in ("long", "short") else prior["net"] if tag == "both" else None
            yield {
                **meta(p, n),
                "起点": first,
                "方向对照": TAGS[tag],
                "成交": a["trades"],
                "基础净额元": amount(a["net"]),
                "加压净额元": amount(s["net"]),
                "原双向中对应贡献元": amount(attributed),
                "重放与原贡献之差元": amount(s["net"] - attributed) if attributed is not None else "",
                "加压盈利年": sum(v > 0 for v in s["annual"].values()),
                "加压回撤元": amount(s["dd"]),
                "加压去最好年再去三笔元": amount(s["after_both"]),
                "加压逐年去最佳一笔元": amount(s["remove_annual"]),
                "加压最弱252日元": amount(s["weakest"]),
                "加压超限": s["breach"],
                "延后基础净额元": amount(cases["delay"]["net"]),
                "延后加压净额元": amount(cases["combined"]["net"]),
                "延后加压超限": cases["combined"]["breach"],
                **{str(y) + "加压元": amount(s["annual"].get(str(y))) for y in YEARS},
                "2023至2026年选择": "、".join({0: "空仓", 1: "多", -1: "空"}[item["chosen"][y]] for y in YEARS[2:])
                if tag == "yearly"
                else "",
            }


def run(check=False):
    x = panel(verified_history())
    original = read(RESULT)["accounts"]
    require(PLAN["status"].startswith("Explanatory"), "QUESTION")
    results = {}
    report = []
    pace = src.Pacer()
    for p, n in accounts():
        if p not in PRODUCTS or n == "rolling":
            continue
        data = results.setdefault(p, {})[n] = collect(x, p, n, original[p][n])
        report.extend(rows(p, n, data))
        pace.pace()
    require(len(report) == 420, "DIRECTION_FAMILY")
    publish(OUT, results, check)
    publish(HERE / "direction.csv", content(report), check)
    print("Directional sensitivity", len(report), "rows", len(report) * 4, "replays, 480 closed training prefixes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
