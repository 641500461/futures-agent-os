"""Explain the availability of every primary fixed-rule proposal under the unchanged budget."""

from collections import Counter
import argparse
from swing_base import HERE, PRODUCTS, NAMES, read, publish, require, limit, START, src
from swing_book import operate, summary, stamp
from swing_rules import RULES, POOLS
from swing_tape import read_product
from swing_eval import EVALUATION
from swing_export import csvbytes, cash
from swing_labels import STATUS, label, HORIZONS
from swing_paths import event_id

REASONS = {
    "occupied": "持仓中或当日退出",
    "budget": "超预算",
    "capital": "保证金不足",
    "band": "开盘价超区间",
    "empty": "开盘无量",
    "trades": "成交",
}


def trace(p, frames, k, tickets):
    trades = {x.begin: x for x in tickets}
    last = -1
    cash_now = START
    h = RULES[k][0]
    for i, r in enumerate(frames):
        if k not in r.side:
            continue
        side = r.side[k]
        risk, reserve = r.checks[h]
        if i <= last:
            yield i, "occupied", risk, reserve, None, None
            continue
        bound = limit(cash_now)
        if risk > bound:
            code = "budget"
        elif reserve > cash_now:
            code = "capital"
        else:
            leg = r.paths[event_id(h, side, "base")]
            code = leg if isinstance(leg, str) else "trades"
        deal = trades.get(i)
        require((deal is not None) == (code == "trades"), "TRACE_ENTRY")
        if deal:
            require(
                deal.cap == bound and deal.before == cash_now and deal.risk == risk and side == deal.side, "TRACE_CAP"
            )
            last = deal.end
            cash_now += deal.priced.net
        yield i, code, risk, reserve, bound, deal


def filters(fields, k):
    """Two post-screen explanations of the existing conditions, not revised entry rules."""
    if k == "band":
        a = abs(fields["eff"]) < 0.32
        signs = [s for s in (1, -1) if s * fields["rsi"] < -0.50]
        b = a and bool(signs)
        c = b and signs[0] * fields["channel"] < -0.5
        return a, b, c, c and signs[0] * fields["q15"] > 0
    require(k == "retake", "NO_ALTERNATE_FILTER")
    s = fields["retake"]
    a = bool(s)
    b = a and s * fields["loc"] > 0
    c = b and s * fields["hour"] > 0
    return a, b, c, c


def focus(p, k, frames, decisions):
    from swing_tape import destination

    # Features are prior-session summaries only.
    raw = read(destination(p))
    detail = {}
    for i, r in enumerate(frames):
        group = r.date[:4] + ("H1" if r.date[5:7] <= "06" else "H2")
        count = detail.setdefault(group, Counter())
        count["total"] += 1
        if not r.ready:
            continue
        count["ready"] += 1
        first, second, third, trigger = filters(raw[i][2], k)
        require(bool(trigger) == (k in r.side), "TRACE_CONDITION")
        count["first"] += first
        count["second"] += second
        count["third"] += third
        count["trigger"] += trigger
        if trigger:
            count[decisions[i]] += 1
    return detail


def main(check=False):
    ev = read(EVALUATION)
    rows = [
        [
            "品种",
            "代码",
            "交易日",
            "合约",
            "规则",
            "标识",
            "持仓类别",
            "方向",
            "事前风险元",
            "保证金及开仓费预留元",
            "当时上限元",
            "结果",
            "开仓时刻",
            "平仓时刻",
            "净额元",
        ]
    ]
    halves = [
        ["品种", "规则", "半年", "总日数", "特征可用", "条件一", "条件二", "条件三", "方向信号", *REASONS.values()]
    ]
    pace = src.Pacer()
    for p in PRODUCTS:
        frames = read_product(p)
        for rule in POOLS[p]:
            trial = ev["results"]["budget"][p]["trials"][rule]
            book = operate(p, frames, rule, "budget")
            a = trial["metrics"]["base"]
            require(summary(book) == a, "TRACE_LEDGER")
            counts = Counter()
            by_day = {}
            for i, code, risk, reserve, cap, t in trace(p, frames, rule, book.orders):
                row = frames[i]
                counts[code] += 1
                by_day[i] = code
                rows.append(
                    [
                        NAMES[p],
                        p,
                        row.date,
                        row.symbol,
                        label(rule),
                        rule,
                        HORIZONS[RULES[rule][0]],
                        "多" if row.side[rule] > 0 else "空",
                        cash(risk),
                        cash(reserve),
                        cash(cap),
                        REASONS[code],
                        stamp(t.leg.start_minute) if t else "",
                        stamp(t.leg.end_minute) if t else "",
                        cash(t.priced.net if t else None),
                    ]
                )
            for name in REASONS:
                if name != "occupied":
                    require(counts[name] == a["stages"].get(name, 0), "TRACE_STAGE_" + STATUS[name])
            if trial["gate"]["pre"]:
                detail = focus(p, rule, frames, by_day)
                for part, obs in detail.items():
                    require(obs["trigger"] == sum(obs[k] for k in REASONS), "TRACE_MONTH")
                    halves.append(
                        [
                            NAMES[p],
                            label(rule),
                            part,
                            *[obs[x] for x in ("total", "ready", "first", "second", "third", "trigger", *REASONS)],
                        ]
                    )
        pace.pace()
    require(len(rows) - 1 == read(HERE / "scope.json")["projections"]["total"]["votes"], "TRACE_TOTAL")
    publish(HERE / "proposals.csv", csvbytes(rows), check)
    publish(HERE / "focus-activity.csv", csvbytes(halves), check)
    print("signed proposals", len(rows) - 1, "half years", len(halves) - 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    main(parser.parse_args().check)
