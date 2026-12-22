"""Second accounting path from proposal signs and lot outcomes. No use of replay/selection functions."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import gzip
import json
from pathlib import Path

from signals import BOOK

ROOT = Path(__file__).resolve().parent
PHASES = ("fit", "check", "test", "seen")
BASES = ("base", "project", "double", "stress", "later", "combined")
AUDITS = ("long", "short", "opposite")


def ensure(flag, *info):
    if not flag:
        raise ValueError("/".join(str(x) for x in info))


def deliveries(product, receipt, number, case):
    """Group consecutive marks into entire trades before posting either leg's charges."""
    code = receipt["signals"][number]
    rule = BOOK[code]
    h = rule.horizon
    carry = h in ("SW", "ON")
    button = ("night", "open", "hour", "pm", "late").index(rule.key)
    records = receipt["records"]
    signs = []
    for r in records:
        side = {"-": -1, "+": 1, "0": 0}[r[4][number]]
        available = bool(r[3] & (1 << button))
        ensure(not side or available, product, code, "unavailable")
        if case == "long":
            side = int(available)
        if case == "short":
            side = -int(available)
        if case == "opposite":
            side = -side
        signs.append(side)
    lag = 2 if case in ("later", "combined") else 0
    projected = []
    open_now = []
    limit = len(records) - int(carry)
    for i in range(limit):
        sign = signs[i]
        if not sign:
            ensure(not open_now, "position with no signal")
            continue
        j = i + int(carry)
        path = records[j][5].get(h)
        if path is None:
            return None
        x = path[lag + int(sign < 0)]
        if type(x) is str:
            if open_now or x not in ("unfilled", "budget"):
                return None
            continue
        ensure(len(x) == 16 and x[7] > 0 and x[8] > 0 and x[13] <= min(0, x[0]), "invalid interval")
        settle = i if x[11] else j
        open_now.append((i, settle, sign, records[i][1], x))
        if h != "SW" or x[9] or x[12] or j >= limit or signs[j] != sign or records[i][1] != records[j][1]:
            projected.append(open_now)
            open_now = []
    ensure(not open_now, "unfinished projection")
    return projected


def recalc(product, receipt, number, case):
    orders = deliveries(product, receipt, number, case)
    if orders is None:
        return None, None
    delayed = case in ("stress", "combined", "double")
    mult = 1
    if case in ("stress", "combined"):
        mult = 4 if product == "DCE.i" else 2
    slips = 2 if delayed else 1
    dates = [r[0] for r in receipt["records"]]
    cash = [0] * len(dates)
    totals = Counter()
    realized = []
    for group in orders:
        first, _, side, symbol, a = group[0]
        _, finish, _, _, b = group[-1]
        ensure(all(row[2:4] == (side, symbol) for row in group), "changed month or side while held")
        margin_in = a[7] * slips
        margin_out = b[8] * slips
        entry_fee = (a[3 if delayed else 1] - margin_in) * mult
        same = b[4 if delayed else 2]
        old = b[6 if delayed else 5]
        book_fee = old if len(group) > 1 else (same if case == "project" else max(same, old))
        exit_fee = (book_fee - margin_out) * mult
        ensure(min(entry_fee, exit_fee) >= 0, "negative charge")
        cash[first] -= entry_fee + margin_in
        cash[finish] -= exit_fee + margin_out
        for _, day, _, _, leg in group:
            cash[day] += leg[0]
        raw = sum(g[4][0] for g in group)
        net = raw - entry_fee - exit_fee - margin_in - margin_out
        realized.append(net)
        totals.update(
            {
                "long": int(side == 1),
                "long_net": net if side == 1 else 0,
                "short_net": net if side < 0 else 0,
                "win": int(net > 0),
                "gross": raw,
                "slip": margin_in + margin_out,
                "fees": entry_fee + exit_fee,
                "stops": b[9],
                "gaps": b[10],
                "thin_adjusted": min(0, net) if any(r[4][15] for r in group) else net,
                "intervals": len(group),
            }
        )
    yearly = defaultdict(int)
    periods = defaultdict(int)
    peak = balance = dd = 0
    for d, v in zip(dates, cash, strict=True):
        yearly[d[:4]] += v
        periods[d[:4] + ("H1" if d[5:7] <= "06" else "H2")] += v
        balance += v
        if balance > peak:
            peak = balance
        dd = max(dd, peak - balance)
    ensure(sum(realized) == balance, "cash not reconciled")
    result = {
        key: totals[key]
        for key in (
            "long",
            "long_net",
            "short_net",
            "win",
            "gross",
            "slip",
            "fees",
            "stops",
            "gaps",
            "thin_adjusted",
            "intervals",
        )
    }
    result.update(
        net=balance,
        best=max(realized, default=0),
        worst=min(realized, default=0),
        annual=dict(yearly),
        half=dict(periods),
        trades=len(orders),
        drawdown=dd,
        trimmed=balance - sum(sorted([x for x in cash if x > 0])[-3:]),
    )
    return result, dict(dates=dates, cash=cash, deals=realized, entry_budgets=[g[0][4][14] for g in orders])


def limits():
    raw = json.loads((ROOT.parent / "bar-review/costs.json").read_text())
    caps = {int(Decimal(r["cap"]) * 100) for r in raw.values()}
    ensure(len(caps) == 1, "different caps")
    return min(caps)


def stability(a, d, cap, width=60):
    """Descriptive only. The original protocol stays fixed."""
    values = d["cash"]
    windows = [sum(values[k : k + width]) for k in range(len(values) - width + 1)]
    require_data = bool(windows)
    idx = min(range(len(windows)), key=windows.__getitem__) if require_data else None
    funds = a["gross"] - a["fees"]
    return dict(
        windows=len(windows),
        positive=sum(x > 0 for x in windows),
        worst_window=min(windows, default=None),
        low_range=[d["dates"][idx], d["dates"][idx + width - 1]] if require_data else [],
        risk_above=sum(v > cap for v in d["entry_budgets"]),
        loss_above=sum(v < -cap for v in d["deals"]),
        worst_budget=max(d["entry_budgets"], default=None),
        break_even=round(funds / a["slip"], 3) if a["slip"] else None,
        max_loss=max(0, -min(d["deals"], default=0)),
    )


def verify_stage(stage):
    def packed(key):
        return json.loads(gzip.decompress((ROOT / f"{stage}.{key}.json.gz").read_bytes()))

    data = packed("derived")
    book = packed("metrics")
    cap = limits()
    output = {}
    count = unresolved = 0
    for product, receipt in data["receipts"].items():
        for idx, code in enumerate(receipt["signals"]):
            options = BASES + AUDITS if stage in ("test", "seen") else BASES
            for case in options:
                a, s = recalc(product, receipt, idx, case)
                result = book[product][code][case]
                if not a:
                    ensure(result["net"] is None and not result["valid"], "missing liquidation")
                    unresolved += 1
                    continue
                for key, value in a.items():
                    ensure(result[key] == value, product, code, case, key)
                count += 1
                if stage in ("test", "seen") and case == "base":
                    output[product] = stability(a, s, cap)
    return dict(stage=stage, reconciled=count, interrupted=unresolved, cap=cap, statistics=output)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--stage", choices=PHASES)
    args = parser.parse_args()
    phases = [args.stage] if args.stage else PHASES
    audit = {}
    for stage in phases:
        data = verify_stage(stage)
        audit[stage] = data
        print(stage, data["reconciled"], "cash paths agree", data["interrupted"], "halted")
    if not args.stage:
        result = json.dumps(audit, sort_keys=True, indent=2) + "\n"
        path = ROOT / "cash-audit.json"
        if args.check:
            ensure(path.read_text() == result, "different audit")
        else:
            path.write_text(result)


if __name__ == "__main__":
    main()
