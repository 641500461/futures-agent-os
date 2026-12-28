"""Reader's guide to the locked panel, with comparisons on the same clock and same capital."""

from __future__ import annotations

import argparse
from balance_rules import HERE, DAYS, NAMES, HOG, RULES, SPECS, STARTS, BOTH, read, publish, require
from balance_eval import CASH, RESULT, PAIR
from balance_calendar import OUTPUT as CALENDAR
from balance_labels import group, NICK
from balance_joint import OUTPUT as JOINT
from balance_windows import OUTPUT as WINDOWS, SIZE
from balance_misses import OUTPUT as MISSED
from balance_diagnostics import AUDIT
from balance_members import OUTPUT as MEMBERS, BOOKS
from balance_mixed import OUTPUT as MIXED, N
from protect_report import compact, page, pack

NAMES_OF_BOOKS = {
    "AV.HS.FL.YC.one": ("四品种单仓", "聚丙烯月差过滤，棉花收盘保本，不含沪铜"),
    "AV.CR.HS.FL.YC.one": ("五品种 · 双重保护", "在四品种上加入沪铜，1R 和跳空空间同时满足才过夜"),
    "AV.CA.HS.FL.YC.one": ("五品种 · 1R", "在四品种上加入沪铜，达到 1R 才过夜"),
    "SA.HS.FC.YC.one": ("四品种 · 原规则", "聚丙烯不加月差过滤，棉花不移至保本位"),
    "SA.CA.HS.FC.YC.one": ("五品种 · 原规则", "四品种原规则加沪铜 1R 隔夜"),
    "AV.HS.FL.YC.two": ("四品种两仓", "可同时持有两个不同品种，合计预算与单仓相同"),
    "HS.FL.one": ("生猪与棉花", "仅保留饲料确认的生猪空头和棉花双信号，共用一仓"),
    "AV.HS.FL.YT.one": ("四品种 · 豆油 2R", "仅将豆油改为两倍初始止损距离止盈"),
}
HIGHLIGHTS = [BOOKS[i] for i in (0, 2, 1, 5, 7, 6, 3, 4)]
SINGLES = ("SA", "AV", "AM", "AD", "CN", "CA", "CR", "HS", "FL", "YC", "YT")
DIFF = (
    ("SA", "AV"),
    ("CA", "CR"),
    ("HS", "HS.FL.one"),
    (BOOKS[0], BOOKS[2]),
    (BOOKS[0], BOOKS[1]),
    (BOOKS[0], BOOKS[5]),
    (BOOKS[0], BOOKS[7]),
)


def headline(m):
    return {
        k: m[k]
        for k in (
            "trades",
            "net",
            "gross",
            "fee",
            "slip",
            "pct",
            "factor",
            "dd",
            "dd_pct",
            "winrate",
            "after_both",
            "annual",
            "breach",
            "overnights",
        )
    }


def annual_fills(n, year, c, t, results, audit, missed, dependence, members):
    g = t["scores"][n]
    m = g[c]
    k = t["daily"][n][c]["journey"]
    a = audit[year][c][n]
    z = missed[year][c][n]
    b = results[n]["bounds" if year == "2021" else "recent_bounds"][c]
    limits = compact(b)
    values = dependence[year]["values"][n][c]
    require(limits == [min(w["ranks"][i] for w in values) for i in range(3)], "LOWER_ENDPOINT")
    bands = limits + [min(w["bounds"][i] for w in values) for i in range(2)]
    scenarios = [c, "plus5_" + c, "plus10_" + c, "combined" if c == "stress" else "delay", "through_" + c]
    timing = [[g[k][v] for v in ("trades", "net", "dd", "after_both", "breach")] for k in scenarios]
    components = []
    for p, key, _ in SPECS[n].rules:
        u = a["without"][p]
        contribution = members[year][c][n][p]
        w = contribution["count"]
        credit = contribution["net"]
        require(credit["last"] == u["actual"] and u["actual"] == m["net"] - u["net"], "CHECK_EFFECT")
        components.append(
            dict(
                p=p,
                key=key,
                direct=u["contribution"],
                actual=u["actual"],
                replaced=u["substitution"],
                without=u["net"],
                dd=u["dd"],
                tail=u["tail"],
                orders=w,
                positive=credit["up"],
                sum=credit["total"],
                solo=credit["first"],
            )
        )
    require(sum(v["direct"] for v in components) == m["net"], "CONTRIBUTIONS")
    missed_one = z["rows"][z["tail_worst"]]
    return dict(
        **headline(m),
        components=components,
        timing=timing,
        limits=bands,
        duration=k["duration"],
        losing=k["losing"],
        hog=a["components"][HOG]["net"],
        monthly=k["months"],
        tariff=a["tariff"]["net"],
        tick=a["overall"]["extra_tick_net"],
        worst_net=z["worst_net"],
        worst_tail=z["worst_tail"],
        tail_count=z["positive_tail"],
        miss_day=missed_one["when"],
        miss_market=missed_one["p"],
        skip=a["omit"]["minimum"],
        flags=results[n]["gate"]["failed"],
    )


def comparisons(contrasts, y, c):
    rows = []
    for a, b in DIFF:
        r = contrasts[y][a + ">" + b][c]
        t = r["change"]
        rows.append(
            dict(
                before=a,
                after=b,
                net=r["delta"],
                dd=r["dd"],
                bounds=compact(r["bounds"]),
                shared=t["shared"],
                repriced=t["repriced"],
                added=t["added"],
                extra=t["extra"],
                dropped=t["dropped"],
                lost=t["lost"],
            )
        )
    return rows


def years():
    data = []
    order = ("four", "five", "pair", *NAMES)
    for key in order:
        for y, fold in read(CALENDAR).items():
            if key not in fold["groups"]:
                continue
            s = fold["groups"][key]
            n = s["leader"]
            d = s["test"][n]
            data.append(
                dict(
                    year=y,
                    k=key,
                    name=NICK[key],
                    winner=n,
                    n=s["n"],
                    unique=s["paths"],
                    ahead=s["ahead"],
                    same=s["same"],
                    net=d["stress"]["net"],
                    dd=d["stress"]["dd"],
                    median=s["median"],
                    delay=d["combined"]["net"],
                    trades=d["stress"]["trades"],
                )
            )
    require(len(data) == 32, "CHRONOLOGICAL_EXHIBIT")
    return data


def produce():
    cash = read(CASH)
    results = read(RESULT)["accounts"]
    audit = read(AUDIT)
    missed = read(MISSED)
    windows = read(WINDOWS)
    dependence = read(JOINT)
    members = read(MEMBERS)
    mixed = read(MIXED)
    contrasts = read(PAIR)
    cards = []
    for n in HIGHLIGHTS:
        name, reason = NAMES_OF_BOOKS[n]
        cases = {
            str(y) + "-" + c: annual_fills(n, str(y), c, cash[str(y)], results, audit, missed, dependence, members)
            for y in STARTS
            for c in BOTH
        }
        switches = {y: {mode: q["summary"][n] for mode, q in t.items()} for y, t in mixed.items()}
        cards.append(
            dict(
                key=n, name=name, reason=reason, group=group(SPECS[n]), cases=cases, windows=windows[n], mixed=switches
            )
        )
    context = {}
    for y, t in cash.items():
        for c in BOTH:
            a = audit[y][c]
            match = a["HS.FL.one"]["pair"]
            market = []
            for n in SINGLES:
                p = SPECS[n].group
                own = a[n]["overall"]
                market.append(
                    dict(
                        key=n,
                        p=p,
                        group=NAMES[p],
                        name=RULES[p][n][0],
                        **headline(t["scores"][n][c]),
                        over=own["gap_stops"],
                        carried=own["carried"],
                    )
                )
            context[y + "-" + c] = dict(offset=match, legs=market, pairs=comparisons(contrasts, y, c))
    require(cards[0]["key"] == BOOKS[0] and len(mixed["2021"]["never"]["paths"][BOOKS[0]]) == N, "CARD_COUNT")
    return dict(
        mode="pure_script",
        authority="research_only",
        promotion=False,
        schedule_change=False,
        days=DAYS,
        names=NAMES,
        accounts=len(results),
        passes=sum(t["gate"]["full"] for t in results.values()),
        economic=sum(t["gate"]["cost_and_tail"] for t in results.values()),
        window=SIZE,
        draws=N,
        cards=cards,
        calendar=years(),
        context=context,
        mixed_pairs={y: {mode: d["changes"] for mode, d in tests.items()} for y, tests in mixed.items()},
    )


def evaluate(check=False):
    data = produce()
    template = (HERE / "compare.html.in").read_text(encoding="utf-8")
    page(template, HERE / "compare.html", "单仓组合 · 成本、回撤与品种贡献", data, check)
    publish(HERE / "compare-result.json", (pack(data) + "\n").encode("utf-8"), check)
    print("Decision page", len(data["cards"]), "books", data["accounts"], "predefined accounts")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
