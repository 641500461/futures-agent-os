"""Check every proposed completed outcome, whether a simulated account could afford it or not."""

from __future__ import annotations

import argparse
from collections import Counter
from market_scope import HERE, PRODUCTS, grid, costs, require, publish, prior
from specialized_eval import archive_series
from specialized_rules import studies


def check_series(values):
    dates, index = prior.dates()
    pos = {d: i for i, d in enumerate(dates)}
    counts = Counter()
    units = Counter()
    for row in values:
        d = row["day"]
        for p in PRODUCTS:
            for study in studies(p, True):
                signal = row["events"].get(p, {}).get(study.key)
                if not signal:
                    continue
                for v in signal["paths"].values():
                    if isinstance(v, str):
                        counts[v] += 1
                        continue
                    last = v["through"]
                    n = pos[last] - pos[d] + 1
                    require(n == len(v["marks"]) > 0 and d[:4] == last[:4], "MARK_LENGTH")
                    require(v["reason"] in ("stop", "target", "roll", "time", "spread", "cut", "flat"), "BAD_REASON")
                    changed = False
                    for j, (q, s, fee) in enumerate(zip(signal["products"], signal["months"], v["costs"], strict=True)):
                        if study.kind != "curve" or not j:
                            require(all(index[q][t][0] == s for t in dates[pos[d] : pos[last]]), "HELD_POST_ROLL")
                            changed |= index[q][last][0] != s
                        economics, rate, shock = costs(q)
                        expected = [grid(q, t) * economics.mult for t in (d, last)]
                        require(fee[4:] == expected + [shock] and min(fee) >= 0 and rate > 0, "TICKS")
                        require(all(vv[j] % economics.mult == 0 for vv in v["marks"]), "CASH_SCALE")
                        counts["legs"] += 1
                        if q == "DCE.y":
                            require(expected == [2000 if t < "2026-04-10" else 1000 for t in (d, last)], "Y_GRID")
                            units["/".join(map(str, expected))] += 1
                    require(
                        v["reason"] in ("roll", "stop", "spread", "target") if changed else v["reason"] != "roll",
                        "ROLL",
                    )
                    counts["close_on_switch"] += changed
                    counts["closed"] += 1
                    counts["legs_on_switch"] += int(changed) * len(v["costs"])
                    counts["pairs"] += len(v["costs"]) == 2
    return dict(paths=counts, soybean_tick_fen=units)


def verify(check=False):
    from subbar_compare import revised
    from market_scope import read

    raw, _ = archive_series()
    main = check_series(raw)
    finer = revised(raw, read(HERE / "subbar-edits.json.gz"))
    for r in finer:
        for p, table in r["events"].items():
            for study in studies(p, True):
                if study.kind == "prior":
                    table.pop(study.key, None)
    result = dict(primary_including_controls=main, five_minute_new=check_series(finer))
    publish(HERE / "path-audit.json", result, check)
    print(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    verify(parser.parse_args().check)
