"""One locked confirmation pass on the observed sample. Fund both versions independently."""

from __future__ import annotations

import argparse
from collections import Counter

from spread_source import HERE, PRODUCTS, YEARS, DAYS, TIERS, NAMES, read, publish, require, src
from spread_confirm_inputs import confirm, inputs, DECISION
from spread_collect import assemble
from spread_account import WALK, matched, operate, metrics, calendar, identity
from spread_allocation import policy, component, stats, PAIRS
from spread_signals import KEYS
from spread_labels import CASELABEL, amount
from spread_stability import file_buffer
from spread_statistics import synchronized, WIDTHS, grade
from spread_eval import summarize, OUTPUT
from spread_training import train

TARGET = HERE / "confirmation-results.json.gz"
FAMILY = 1460
EXPANDED = 3000


def split_risk(book, case, filtering):
    """On exactly the original funded days, keep each leg's actual costs. No standalone entrances."""
    cases = {choice: ([0] * len(book.days), [0] * len(book.days), Counter()) for choice in (True, False)}
    for t in book.orders:
        require(len(t.products) == 2 and t.key.startswith("P"), "PAIR_ONLY")
        keep = filtering[t.products[0], t.key, t.begin].reason == DECISION
        one, pair, out = cases[keep]
        one[t.begin : t.end + 1] = component(t, case, 0)
        pair[t.begin : t.end + 1] = t.priced.pnl
        out["trades"] += 1
    result = {}
    for keep, (one, pair, out) in cases.items():
        out["first"], out["joint"] = sum(one), sum(pair)
        (out["dd_first"], out["vol_first"], _), (out["dd_joint"], out["vol_joint"], _) = stats(one), stats(pair)
        result["retained" if keep else "excluded"] = out
    require(sum(r["joint"] for r in result.values()) == sum(book.net), "MATCHED_JOINT")
    return result


def add(series, tag, path):
    require(len(path) == len(DAYS), "COMMON_DATES")
    series.setdefault(tuple(path), []).append(tag)


def intervals(series, pace):
    require(all(sum(s) > 0 for s in series), "LOWER_BOUND_SCOPE")
    curves = dict(enumerate(series))
    result = {}
    for width in WIDTHS:
        estimates = synchronized(curves, width, family=FAMILY, wider=EXPANDED, pace=pace)
        for i, path in curves.items():
            for tag in series[path]:
                result.setdefault(tag, []).append(estimates[i])
        src.log("confirmed intervals", width, len(curves))
    return result


def evaluate(primary, filtered, inputs_by_date, reference, pace):
    # Select once per year from the restricted history. Both versions carry their own cash over time.
    summary = Counter()
    samples = {}
    scores = {}
    decisions = {}
    for p in PRODUCTS:
        old = calendar(primary, p)
        new = calendar(filtered, p)
        history = {}
        for y in YEARS[2:]:
            seq = [r for r in filtered if int(r["day"][:4]) < y]
            history[str(y)] = train(seq, p, pace)["selection"]
            require(history[str(y)]["training_end"][:4] == str(y - 1), "END_OF_HISTORY")
        decisions[p] = history
        changed = policy(history)
        prior = policy(reference[p]["choices"])
        for key, tier in [*((a, t) for a in KEYS for t in TIERS), (None, None)]:
            title = identity(key, tier) if key else WALK
            tag = p + "/" + title
            previous = reference[p]["scores"][title]["metrics"]
            paths = {}
            row, books = summarize(new, pace, summary, paths, tag, key, tier, policy=None if key else changed)
            cash = row["metrics"]
            gate = grade(cash, [], not key)
            if gate["executable"]:
                add(samples, tag, paths[tag])
            delta = {}
            differences = {}
            side = {}
            for case in PAIRS:
                og = operate(old, case, key, tier, policy=None if key else prior)
                require(metrics(og) == previous[case], "REFERENCE")
                after = books[case]
                diff = matched(og, after)
                delta[case] = diff
                shifts = [v - u for u, v in zip(og.net, after.net, strict=True)]
                differences[case] = [0] * row["offset"] + shifts
                require(sum(shifts) == diff["delta"], "COUNTERFACTUAL")
                if key and key.startswith("P"):
                    side[case] = split_risk(og, case, inputs_by_date)
            both = all(delta[case]["delta"] > 0 for case in PAIRS)
            if both:
                for case in PAIRS:
                    add(samples, tag + "/" + case, differences[case])
            scores[tag] = dict(
                values=cash, delta=delta, exposure=side, gate=gate, both=both, ledger=row["ledger"], daily=row["daily"]
            )
        src.log("confirmed", p, len(scores))
    require(len(scores) == 730 and summary["replays"] == 8030, "CELL_COUNT")
    levels = intervals(samples, pace)
    for tag, r in scores.items():
        r["blocks"] = levels.get(tag, [])
        r["gate"] = grade(r["values"], r["blocks"], tag.endswith("/walk"))
        r["delta_blocks"] = {c: levels.get(tag + "/" + c, []) for c in PAIRS}
        r["delta_pass"] = r["both"] and all(
            len(r["delta_blocks"][c]) == 3 and min(v["corrected"] for v in r["delta_blocks"][c]) > 0 for c in PAIRS
        )
        for field in ("economic", "executable", "individual", "family", "strong"):
            summary[field] += int(r["gate"][field])
        summary["both_improved"] += int(r["both"])
        summary["adjusted_improved"] += int(r["delta_pass"])
    summary["distinct_positive_paths_tested"] = len(samples)
    return dict(accounts=scores, decisions=decisions, stats=summary)


def csvs(result):
    table, w = file_buffer(
        "品种 代码 编号 成交 基础净额元 加压净额元 加压去三笔元 基础超限 基础回撤元 胜率% 盈利因子 原成交 保留 新增 挤掉 "
        "基础改善元 加压改善元 最低单项元 最低1460项元 最低3000项元 经济通过 第二腿通过 校正通过 两成本均改善 改善校正通过 未过检查"
    )
    split, s = file_buffer(
        "品种 代码 编号 成本 分类 成交笔数 首腿净额元 双腿净额元 首腿日盈亏标准差元 双腿日盈亏标准差元 同期首腿最大回撤元 双腿最大回撤元"
    )
    walk, z = file_buffer("品种 代码 检验年 训练截至 可选数 使用规则 笔数 净额元 加压净额元")
    for tag, row in result["accounts"].items():
        p, key = tag.split("/")
        a, b = (row["values"][k] for k in PAIRS)
        x, y = (row["delta"][k] for k in PAIRS)
        g = row["gate"]
        zmin = [amount(min((v[k] for v in row["blocks"]), default=None)) for k in ("low", "corrected", "joint")]
        w.writerow(
            [
                NAMES[p],
                p,
                key,
                a["trades"],
                amount(a["net"]),
                amount(b["net"]),
                amount(b["ex3"]),
                a["breach"],
                amount(a["dd"]),
                a["winrate"],
                a["factor"],
                x["kept"] + x["displaced"],
                x["kept"],
                x["added"],
                x["displaced"],
                amount(x["delta"]),
                amount(y["delta"]),
                *zmin,
                int(g["economic"]),
                int(g["executable"]),
                int(g["family"]),
                int(row["both"]),
                int(row["delta_pass"]),
                "/".join(g["failed"]),
            ]
        )
        if key == WALK:
            for year, choice in result["decisions"][p].items():
                z.writerow(
                    [
                        NAMES[p],
                        p,
                        year,
                        choice["training_end"],
                        choice["eligible"],
                        choice["pick"] or "现金",
                        a["counts"][year],
                        amount(a["annual"][year]),
                        amount(b["annual"][year]),
                    ]
                )
        for case, parts in row["exposure"].items():
            for marker, c in parts.items():
                s.writerow(
                    [
                        NAMES[p],
                        p,
                        key,
                        CASELABEL[case],
                        "保留" if marker == "retained" else "排除",
                        c["trades"],
                        *[amount(c[f]) for f in ("first", "joint", "vol_first", "vol_joint", "dd_first", "dd_joint")],
                    ]
                )
    return {"confirmation": table, "confirmation-pairs": split, "confirmation-walk": walk}


def run(check=False):
    primary = assemble(True)
    filtered, by_date, counts, files = confirm(primary, inputs())
    result = evaluate(primary, filtered, by_date, read(OUTPUT)["products"], src.Pacer())
    result["reasons"] = counts
    for k, f in {**files, **csvs(result)}.items():
        publish(HERE / (k + ".csv"), f.getvalue().encode("utf-8-sig"), check)
    publish(TARGET, result, check)
    print(result["stats"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    run(p.parse_args().check)
