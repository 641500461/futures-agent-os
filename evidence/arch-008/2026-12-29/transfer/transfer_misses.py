"""Miss one accepted entry and let the whole book trade again. Never erase a realized fill after the event."""

from __future__ import annotations
import argparse
from transfer_rules import HERE, PRIOR, SPECS, STARTS, WINDOWS, PAIRS, CU, require, read, publish, src, build
from transfer_eval import CASH
from protect_dependence import omitting
from protect_book import operate, summary
from balance_misses import omit_in_turn
from protect_labels import content, amount as money

OUTPUT = HERE / "single-miss.json.gz"
PARENTS = {b: a for t, a, b in PAIRS if t == "metal"}
SCOPE = sorted(set(WINDOWS) | set(PARENTS))


def copper_only(x, spec, year, target, pace):
    b = operate(x, spec, "stress", first=year)
    require(summary(b, True) == target, "MISS_CONTROL")
    trades = [t for t in b.orders if CU in t.products]
    offset = len(x.days) - len(b.days)
    out = []
    for i, t in enumerate(trades):
        out.append(omitting(x, b, spec, "stress", year, t, offset))
        if pace and i % 12 == 11:
            pace.pace()
    require(len(out) == len({t.begin for t in trades}), "INDEPENDENT_MISSES")
    return dict(rows=out)


def evaluate(check=False):
    funds = read(CASH)
    previous = read(PRIOR / "single-miss.json.gz")
    x, _ = build()
    pace = src.Pacer()
    out = {}
    table = []
    for year in STARTS:
        y = str(year)
        trials = {}
        out[y] = {"stress": trials}
        count = common = 0
        for n in SCOPE:
            m = funds[y]["scores"][n]["stress"]
            if n in WINDOWS:
                q = omit_in_turn(x, SPECS[n], year, "stress", m, pace)
                if n in previous[y]["stress"]:
                    require(previous[y]["stress"][n] == q, "PRIOR_MISSES")
                    common += 1
                q["scope"] = "all"
            else:
                q = copper_only(x, SPECS[n], year, m, pace)
                q["scope"] = "copper"
            trials[n] = q
            count += len(q["rows"])
            if n in PARENTS:
                a = PARENTS[n]
                parent = funds[y]["scores"][a]["stress"]["net"]
                rows = [v for v in q["rows"] if v["p"] == CU]
                delta = [v["net"] - parent for v in rows]
                idx = min(range(len(rows)), key=delta.__getitem__, default=None)
                q["copper"] = dict(
                    parent=a,
                    original=m["net"] - parent,
                    count=len(rows),
                    up=sum(z > 0 for z in delta),
                    low=min(delta, default=None),
                    worst=rows[idx]["when"] if rows else None,
                )
                z = q["copper"]
                table.append(
                    {
                        "起点": year,
                        "账户": n,
                        "无铜账户": a,
                        "加铜净变化元": money(z["original"]),
                        "逐笔漏掉沪铜次数": len(rows),
                        "漏后仍优于无铜次数": z["up"],
                        "最弱差额元": money(z["low"]) if rows else None,
                        "最弱漏单日": z["worst"],
                    }
                )
            pace.pace()
        require(common >= 1, "PRIOR_CONTROLS")
        print("Independent omissions", year, count, "matched control books", common, flush=True)
    publish(OUTPUT, out, check)
    publish(HERE / "miss-copper.csv", content(table), check)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    evaluate(p.parse_args().check)
