"""Post-selection analysis of all sixteen possible opening minutes. Never selects a new clock."""

from __future__ import annotations

import argparse
from collections import Counter
from statistics import median

from focus_rules import HERE, YEARS, CU, require, read, publish, src
from focus_clock import SET, KEY, TIMES, DATA
from focus_clock_source import validate
from focus_eval import BOTH, RESULT, concentration
from focus_walk import load_until, panel, Panel
from focus_tables import COST, REASONS, SIDES, EXIT, amount, percent, stamp
from focus_placebo import diagnose
from spread_account import operate, identity, matched, metrics
from spread_eval import validate_book
from spread_stability import file_buffer

TIERS = tuple(SET["tiers"])
OUTPUT = HERE / "timing.json.gz"
LIMITS = ("trades", "net", "dd", "breach", "ex3", "after_year", "after_both", "gaps", "intraday_over", "annual")
SHIFTS = ("same", "added", "missed")


def clock(t):
    return f"{t // 60:02d}:{t % 60:02d}"


def substitute(x, slot, entries=None):
    require(slot in TIMES and (entries is not None or slot in (630, 645)), "SLOT")
    values = []
    for day, signal in zip(x.days, x.tables[KEY], strict=True):
        if not signal:
            values.append(signal)
            continue
        if entries is None:
            leg = signal["paths"]["base" if slot == 630 else "delay"]
        else:
            leg = entries[day][slot - 630]
        values.append(dict(signal, paths={"base": leg}))
    return Panel(x.days, {KEY: tuple(values)})


def replay(x, case, tier, ref=None):
    log = []
    b = operate(x, case, KEY, tier, journal=log)
    validate_book(b, case)
    require(b.signals == len(log) == SET["signals"] and not b.incomplete, "SIGNALS")
    m = {**metrics(b), **concentration(b)}
    if ref:
        require(all(v == m[k] for k, v in ref.items()), "CLOCK_REFERENCE")
    return b, {d: s for d, _, s, _, _ in log}, m


def status(t, state):
    if t is None:
        require(state in ("held", "budget", "band", "empty", "capital"), "NO_FILL")
        return dict(state=state, net=0)
    require(state == "trades", "FILL")
    leg = t.leg
    return dict(
        state=state,
        net=t.priced.net,
        end=leg.end,
        day=leg.through,
        gap=leg.gap,
        reason=leg.reason,
        gross=sum(sum(row) for row in leg.marks),
        risk=t.risk,
        cap=t.cap,
    )


def compare(left, right):
    a, ja, ma = left
    b, jb, mb = right
    require(a.days == b.days and ja.keys() == jb.keys(), "CLOCK_DATE")
    original = {a.days[t.begin]: t for t in a.orders}
    changed = {b.days[t.begin]: t for t in b.orders}
    rows = []
    for day in sorted(original.keys() | changed.keys()):
        u, v = original.get(day), changed.get(day)
        if u and v:
            require(u.months == v.months and u.side == v.side and u.risk == v.risk, "SAME_SIGNAL")
        k = "same" if u and v else "added" if v else "missed"
        one = status(u, ja[day])
        two = status(v, jb[day])
        q = u or v
        rows.append(
            dict(day=day, side=q.side, contract=q.months[0], kind=k, left=one, right=two, delta=two["net"] - one["net"])
        )
    totals = summarize(rows)
    require(totals["delta"] == mb["net"] - ma["net"] == b.cash - a.cash, "EFFECT")
    for year in ma["annual"]:
        require(
            sum(r["delta"] for r in rows if r["day"][:4] == year) == mb["annual"][year] - ma["annual"][year],
            "EFFECT_YEAR",
        )
    return totals, rows


def summarize(rows):
    effects = {"delta": sum(r["delta"] for r in rows)}
    for k in SHIFTS:
        part = [r for r in rows if r["kind"] == k]
        effects[k] = dict(count=len(part), delta=sum(r["delta"] for r in part))
    effects["switch_reason"] = sum(r["left"]["reason"] != r["right"]["reason"] for r in rows if r["kind"] == "same")
    effects["switch_day"] = sum(r["left"]["day"] != r["right"]["day"] for r in rows if r["kind"] == "same")
    effects["with_gap"] = sum(r["delta"] for r in rows if r["left"].get("gap") or r["right"].get("gap"))
    require(effects["delta"] == sum(effects[k]["delta"] for k in SHIFTS), "SHIFT_IDENTITY")
    return effects


def profile(snapshots):
    require(len(snapshots) == len(TIMES), "ALL_MINUTES")
    rs = [m["net"] for m in snapshots]
    return dict(
        minimum=min(rs),
        median=median(rs),
        maximum=max(rs),
        loss={str(y): sum(m["annual"][str(y)] < 0 for m in snapshots) for y in YEARS},
        last_two=sum(min(m["annual"][str(y)] for y in YEARS[-2:]) <= 0 for m in snapshots),
        positive_all=sum(min(m["annual"].values()) > 0 for m in snapshots),
        intact=sum(m["after_both"] > 0 for m in snapshots),
        independent=False,
    )


def references(x, cu, tier, case):
    ref = cu["accounts"][identity(KEY, tier)]["metrics"]
    a = replay(substitute(x, 630), case, tier, ref[case])
    b = replay(substitute(x, 645), case, tier, ref["delay" if case == "base" else "combined"])
    return a, b


def matches(x, cu, pace=None):
    out = {}
    for case in BOTH:
        a, b = (references(x, cu, t, case)[0] for t in TIERS)
        change = matched(a[0], b[0])
        check, rows = compare(a, b)
        require(change["delta"] == check["delta"] and check["same"]["delta"] == 0, "CAP_CONTROL")
        out[case] = dict(summary=change, rows=[r for r in rows if r["kind"] != "same"])
    controls = {str(tier): diagnose(x, CU, cu, pace, anchor=(KEY, tier)) for tier in TIERS}
    return dict(controls=controls, budget=out)


def process(x, cu, entries, pace=None):
    result = {}
    for tier in TIERS:
        groups = {}
        for case in BOTH:
            ref, late = references(x, cu, tier, case)
            snaps = []
            for minutes, slot in [(5, 630), (5, 645), *((1, t) for t in TIMES)]:
                b = (ref if slot == 630 else late) if minutes == 5 else replay(substitute(x, slot, entries), case, tier)
                m = b[2]
                s = Counter(b[1].values())
                require(sum(s.values()) == SET["signals"] and s["trades"] == m["trades"], "FILL_COUNTS")
                if minutes == 1 and slot in (630, 645):
                    # Match at the daily cash level separately from intrabar effects such as an adverse gap.
                    baseline = ref if slot == 630 else late
                    same = b[0].net == baseline[0].net and b[1] == baseline[1]
                else:
                    same = None
                decomposition, rows = compare(ref, b)
                info = {k: m[k] for k in LIMITS}
                snaps.append(
                    dict(
                        **info,
                        minutes=minutes,
                        time=clock(slot),
                        counts=dict(s),
                        matches=same,
                        effects=decomposition,
                        rows=rows,
                    )
                )
                if pace:
                    pace.pace()
            groups[case] = dict(references=snaps[:2], clocks=snaps[2:], summary=profile(snaps[2:]))
        result[str(tier)] = groups
    return result


def write_state(state):
    if state["state"] != "trades":
        return [REASONS[state["state"]]] + [""] * 7
    return [
        REASONS[state["state"]],
        amount(state["net"]),
        state["day"],
        stamp(state["end"]),
        EXIT[state["reason"]],
        state["gap"],
        amount(state["risk"]),
        amount(state["cap"]),
    ]


def write(data, check):
    annual = " ".join(str(y) + "元" for y in YEARS)
    overview, u = file_buffer(
        "预算 成本 K线分钟 时点 成交 超预算 已占仓 超价带 无量 净额元 回撤元 跳空 亏损超限 盘中过限 去三笔元 去最好年元 同时剔除元 "
        "同日成交 同日差额元 同日出场原因变动 同日出场交易日变动 新增 新增净额元 错过 错过影响元 总差额元 涉及跳空差额元 参考日损益及状态一致 "
        + annual
    )
    desc = "状态 净额元 出场交易日 出场时间 原因 跳空 计划风险元 预算元".split()
    details, v = file_buffer(
        "对照 预算 成本 K线分钟 时点 信号日 合约 方向 变化 净差元 "
        + " ".join(p + n for p in ["原", "对照"] for n in desc)
    )

    def save(kind, head, rows):
        for r in rows:
            v.writerow(
                [
                    kind,
                    *head,
                    r["day"],
                    r["contract"],
                    SIDES[r["side"]],
                    dict(same="同日", added="新增", missed="错过")[r["kind"]],
                    amount(r["delta"]),
                    *write_state(r["left"]),
                    *write_state(r["right"]),
                ]
            )

    for tier, groups in data["profiles"].items():
        for case, bundle in groups.items():
            for r in bundle["references"] + bundle["clocks"]:
                head = [percent(int(tier)), COST[case], r["minutes"], r["time"]]
                s = Counter(r["counts"])
                eff = r["effects"]
                u.writerow(
                    [
                        *head,
                        r["trades"],
                        s["budget"],
                        s["held"],
                        s["band"],
                        s["empty"],
                        amount(r["net"]),
                        amount(r["dd"]),
                        r["gaps"],
                        r["breach"],
                        r["intraday_over"],
                        amount(r["ex3"]),
                        amount(r["after_year"]),
                        amount(r["after_both"]),
                        eff["same"]["count"],
                        amount(eff["same"]["delta"]),
                        eff["switch_reason"],
                        eff["switch_day"],
                        eff["added"]["count"],
                        amount(eff["added"]["delta"]),
                        eff["missed"]["count"],
                        amount(eff["missed"]["delta"]),
                        amount(eff["delta"]),
                        amount(eff["with_gap"]),
                        int(r["matches"]) if r["matches"] is not None else "",
                        *[amount(r["annual"][str(y)]) for y in YEARS],
                    ]
                )
                save("相对5分钟10时30分", head, r["rows"])
    for case, info in data["budget"].items():
        save("调整预算的变动项", ["0.50%至1.00%", COST[case], 5, "10:30"], info["rows"])
    for tag, buff in (("timing", overview), ("timing-effects", details)):
        publish(HERE / f"{tag}.csv", buff.getvalue().encode("utf-8-sig"), check)
    publish(OUTPUT, data, check)


def run(check=False):
    data = read(DATA)
    validate(data)
    x = panel(load_until(YEARS[-1] + 1), CU)
    cu = read(RESULT)["products"][CU]
    slow = src.Pacer()
    result = matches(x, cu, slow)
    result["profiles"] = process(x, cu, data["entries"], slow)
    write(result, check)
    for k, group in result["profiles"].items():
        for case, bundle in group.items():
            print(k, case, bundle["summary"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
