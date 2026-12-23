"""Preceding-year excess-loss diagnostic. No account or simulated order settings change."""

from __future__ import annotations

from collections import Counter, defaultdict
from types import SimpleNamespace
import argparse

from market_scope import HERE, PRODUCTS, NAMES, read, publish, require, prior
from cashbook import price, path_key, operate, TRACK
from specialized_rules import studies
from specialized_eval import archive_series
from specialized_tables import save_table, money, KINDS, NAMES_CASE
from subbar_compare import revised

OUT = HERE / "reserve-results.json.gz"


def gap(event, year):
    amounts = []
    for case in TRACK:
        v = event["paths"][path_key(case)]
        if isinstance(v, str):
            if v == "unresolved":
                return "incomplete"
            require(v in ("empty", "band"), "BAD_HISTORY")
            continue
        require(v["through"] < str(year) and v["reason"] != "open", "LATER_LOSS")
        amounts.append(max(0, -price(SimpleNamespace(**v), case).net - event["risk"]))
    return max(amounts) if amounts else None


def calibrate(earlier, p, year):
    observed = defaultdict(dict)
    invalid = set()
    require(earlier and int(earlier[-1]["day"][:4]) == year - 1, "RESERVE_END")
    for row in earlier:
        d = row["day"]
        require(d < str(year), "RESERVE_LOOKAHEAD")
        for s in studies(p):
            e = row["events"].get(p, {}).get(s.key)
            if not e:
                continue
            value = gap(e, year)
            if value == "incomplete":
                invalid.add(s.kind)
            elif value is not None:
                observed[s.kind][d] = max(value, observed[s.kind].get(d, 0))
    result = {}
    for kind in KINDS:
        states = observed[kind]
        amount = max(states.values()) if len(states) >= 30 and kind not in invalid else None
        result[kind] = dict(amount=amount, observed_dates=len(states), invalid=kind in invalid)
    return result


def protect(data, tables):
    result = []
    for row in data:
        day = row["day"]
        events = {}
        for p in PRODUCTS:
            offers = {}
            for study in studies(p):
                amount = tables[day[:4]][p][study.kind]["amount"]
                prior_event = row["events"].get(p, {}).get(study.key)
                if amount is None or prior_event is None:
                    continue
                offers[study.key] = {**prior_event, "risk": prior_event["risk"] + amount} if prior_event else 0
            events[p] = offers
        result.append(dict(day=day, events=events))
    return result


def score(data, protected):
    values = {}
    for p in PRODUCTS:
        by_rule = {}
        for study in studies(p):
            key = study.key
            outcomes = {}
            for case in TRACK:
                ledgers = {}
                for name, seq in (("normal", data), ("reserved", protected)):
                    result = operate(seq, p, key, case=case)
                    a = result.metric
                    ledgers[name] = dict(
                        trades=a["trades"],
                        net=a["net"],
                        breach=a["breach"],
                        dd=a["dd"],
                        incomplete=a["incomplete"],
                        blocked=result.stages["budget"],
                        unavailable=result.stages["unavailable"],
                        ex3=a["ex3"],
                    )
                outcomes[case] = ledgers
            by_rule[key] = outcomes
        values[p] = by_rule
    return values


def group(values):
    sums = Counter()
    for market in values.values():
        for v in market.values():
            for case in TRACK:
                for name, item in v[case].items():
                    tag = case + "_" + name + "_"
                    for key in ("trades", "breach", "blocked", "unavailable"):
                        sums[tag + key] += item[key]
                    sums[tag + "positive"] += item["net"] > 0
                    sums[tag + "traded"] += item["trades"] > 0
    return sums


def export(doc, check=False):
    amounts = []
    rows = []
    for year, data in doc["tables"].items():
        for p, fees in data.items():
            for tag, v in fees.items():
                amounts.append([year, NAMES[p], p, KINDS[tag], v["observed_dates"], money(v["amount"]) or "样本不足"])
    for key in ("15m", "5m"):
        for p, market in doc[key].items():
            for study in studies(p):
                for case in TRACK:
                    v = market[study.key][case]
                    before, after = v["normal"], v["reserved"]
                    rows.append(
                        [
                            key,
                            NAMES[p],
                            p,
                            study.title,
                            study.key,
                            NAMES_CASE[case],
                            before["trades"],
                            after["trades"],
                            before["breach"],
                            after["breach"],
                            money(before["net"]),
                            money(after["net"]),
                            money(before["dd"]),
                            money(after["dd"]),
                        ]
                    )
    save_table("reserves.csv", "检验年 品种 代码 类型 此前有模拟成交的日期数 最高超额预留元".split(), amounts, check)
    save_table(
        "reserve-effect.csv",
        "撮合粒度 品种 代码 规则 标识 情景 原笔数 加预留后笔数 原超限笔数 加预留后超限笔数 原净额元 加预留后净额元 原回撤元 加预留后回撤元".split(),
        rows,
        check,
    )


def compute(check=False):
    raw, _ = archive_series()
    fitted = {
        str(y): {p: calibrate([v for v in raw if v["day"] < str(y)], p, y) for p in PRODUCTS} for y in prior.YEARS[2:]
    }
    fine = revised(raw, read(HERE / "subbar-edits.json.gz"))
    doc = dict(tables=fitted)
    for name, observations in (("15m", raw), ("5m", fine)):
        series = [row for row in observations if row["day"] >= "2023"]
        # Both matching clocks use the same reserve fitted to the original clock.
        doc[name] = score(series, protect(series, fitted))
        doc[name + "_counts"] = group(doc[name])
    publish(OUT, doc, check)
    export(doc, check)
    return doc


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    compute(parser.parse_args().check)
