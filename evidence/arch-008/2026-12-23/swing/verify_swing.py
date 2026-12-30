"""Read delivered tables as an independent cash ledger. Do not call the trade replay or its pricing functions."""

from __future__ import annotations
import csv
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from statistics import median

from swing_base import HERE, START, SCOPES, PRODUCTS, CASES, NAMES, read, require, src
from swing_rules import RULES, POOLS, CORE, signals
from swing_labels import MODE, SCENARIOS, REASONS, label
from swing_paths import Result
from swing_tape import destination

Funds = {v: k for k, v in MODE.items()}
Variants = {v: k for k, v in SCENARIOS.items()}
LedgerKey = ("own", "external", "stage", "consensus")


def table(name, root=HERE):
    with (root / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        d = csv.DictReader(f)
        data = list(d)
        require(
            len(set(d.fieldnames)) == len(d.fieldnames)
            and all(None not in row and None not in row.values() for row in data),
            "CSV_DIMENSIONS",
        )
        return data


def cents(string):
    v = Decimal(string) * 100
    require(v.is_finite() and v == int(v), "CASH_PRECISION")
    return int(v)


def key(r):
    require(r["品种"] == NAMES[r["代码"]] and r["规则"] == label(r["标识"]), "SOURCE_KEYS")
    return r["代码"], Funds[r["口径"]], r["标识"]


def min_of(text):
    dt = datetime.strptime(text, "%Y-%m-%d %H:%M")
    return (dt.date() - src.EPOCH).days * 1440 + dt.hour * 60 + dt.minute


def check_trades(rows, totals):
    balance = START
    last = None
    annual = Counter()
    columns = ("毛利元", "开仓费元", "平仓费元", "开滑点元", "平滑点元", "净额元")
    acc = Counter()
    for r in rows:
        start, end = r["开仓交易日"], r["平仓交易日"]
        require(start <= end and start[:4] == end[:4] and (last is None or last < start), "TRADE_ORDER")
        require(min_of(r["开仓时刻"]) <= min_of(r["平仓时刻"]), "BAR_SEQUENCE")
        require(cents(r["开仓前权益元"]) == balance and cents(r["预留资金元"]) <= balance, "ENTRY_FUNDS")
        cap = min(100000, balance // 1000)
        require(
            cents(r["单笔上限元"]) == cap and (Funds[r["口径"]] != "budget" or cents(r["事前风险元"]) <= cap), "BAD_CAP"
        )
        x = [cents(r[k]) for k in columns]
        require(x[0] - sum(x[1:5]) == x[5] and min(x[1:5]) >= 0, "RECEIPT_COST")
        balance += x[5]
        require(balance == cents(r["平仓后权益元"]), "EXIT_FUNDS")
        acc.update(dict(zip(columns, x, strict=True)))
        annual[start[:4]] += x[5]
        last = end
    require(len(rows) == totals["trades"] and balance - START == totals["net"], "BOOK_TOTAL")
    require(
        acc["开仓费元"] + acc["平仓费元"] == totals["fee"] and acc["开滑点元"] + acc["平滑点元"] == totals["slip"],
        "BOOK_CHARGES",
    )
    require(all(annual[y] == v for y, v in totals["annual"].items()), "BOOK_YEAR")


def check_fit(studies):
    count = 0
    for y, study in studies.items():
        require(study["through"] == y - 1 and study["target"] == y, "TRAIN_BOUNDARY")
        for q, group in study["evaluations"].items():
            for p, obs in group.items():
                local = {}
                for rule, a in obs.items():
                    r = a["trials"]
                    base = r["base"]
                    require(set(base["annual"]) == {str(yr) for yr in range(2021, y)}, "LOOKAHEAD")
                    ok = all(
                        z["net"] > 0 and z["margin_call"] == 0 and (not z["breach"] or q == "one") for z in r.values()
                    )
                    external = ok and all(z["trades"] >= 12 for z in r.values())
                    grant = (
                        ok
                        and base["trades"] >= 12
                        and base["ex1"] > 0
                        and sum(x > 0 for x in base["annual"].values()) >= 2
                    )
                    low = min(z["score"] for z in r.values())
                    require((grant, external, low) == (a["passed"], a["external"], a["score"]), "FIT_TRIAL")
                    if grant:
                        local[rule] = low
                    count += 1
                choose = study["choices"][q][p]
                selected = sorted(local, key=lambda k: (-local[k], POOLS[p].index(k)))
                require(choose["own"] == (selected[0] if selected else None), "TRAIN_CHOICE")
                peers = []
                for rule in CORE:
                    candidates = [o[rule] for prod, o in group.items() if prod != p]
                    low = median(x["score"] for x in candidates)
                    passed = sum(x["external"] for x in candidates)
                    if passed >= 5 and low > 0:
                        peers.append((low, -CORE.index(rule), rule))
                require(choose["external"] == (max(peers)[2] if peers else None), "EXTERNAL_CHOICE")
    return count


def active_key(p, sc, policy, year, studies):
    if policy in ("consensus", *POOLS[p]):
        return policy
    rec = studies[2024 if policy == "stage" else year]["choices"][sc][p]
    return rec["external" if policy == "external" else "own"]


def rule_at(k, actions):
    if not k:
        return None
    if k != "consensus":
        return (RULES[k][0], actions[k]) if k in actions else None
    for d in (-1, 1):
        if sum(actions.values()) * d < 3:
            continue
        votes = Counter(RULES[j][0] for j, x in actions.items() if x == d)
        if len(votes) < 2:
            return None
        return sorted(("wave", "rider", "short"), key=lambda h: -votes[h])[0], d
    return None


def inspect(data, p, sc, policy, trial, studies, base_receipts):
    """Alternative traversal with an exit calendar. All integer charges and cash days reconciled."""
    year0 = {"own": 2023, "external": 2023, "stage": 2024}.get(policy, 2021)
    timeline = [r for r in data if int(r[0][:4]) >= year0]
    requested = []
    for i, (day, month, actions, limits, outcomes) in enumerate(timeline):
        if actions:
            chosen = active_key(p, sc, policy, int(day[:4]), studies)
            signal = rule_at(chosen, actions)
            if signal:
                requested.append((i, chosen, *signal))
    for c in CASES:
        frozen = trial["metrics"][c]
        cash = START
        traces = [0] * len(timeline)
        until = -1
        n = gross = fee = slip = penalty = breach = over = 0
        for i, chosen, h, side in requested:
            if i <= until:
                continue
            day, month, _, limits, outcomes = timeline[i]
            risk, reserve = limits[h]
            if reserve > cash or (sc == "budget" and risk > min(100000, cash // 1000)):
                continue
            if c == "reverse":
                side = -side
            flavor = {"combined": "delay", "delay": "delay", "longer": "longer", "shorter": "shorter"}.get(c, "base")
            event = outcomes[h[:1] + ("+" if side > 0 else "-") + flavor]
            if isinstance(event, str):
                require(event in ("empty", "band"), "NO_SILENT_EXIT")
                continue
            lgr = Result(*event)
            until = i + len(lgr.marks) - 1
            heavy = c in ("stress", "combined", "double")
            scale = (4 if p == "DCE.i" else 2) if c in ("stress", "combined") else 1
            a = scale * (lgr.opening2 if heavy else lgr.opening)
            b = scale * (lgr.closing2 if heavy else lgr.closing)
            x = lgr.in_tick * (1 + heavy)
            z = lgr.out_tick * (1 + heavy)
            g = sum(lgr.marks)
            net = g - a - b - x - z
            down = net if c == "thin" and net > 0 and lgr.thin else 0
            net -= down
            for j, mark in enumerate(lgr.marks):
                traces[i + j] += mark
            traces[i] -= a + x
            traces[until] -= b + z + down
            if c == "base":
                r = base_receipts[n]
                require(
                    (r["实际标识"], r["合约"], r["方向"], r["开仓交易日"], r["平仓交易日"], r["离场"])
                    == (chosen, month, "多" if side > 0 else "空", day, timeline[until][0], REASONS[lgr.reason]),
                    "TICKET_REASON",
                )
                require(
                    (min_of(r["开仓时刻"]), min_of(r["平仓时刻"])) == (lgr.start_minute, lgr.end_minute), "TICKET_TIME"
                )
                require(
                    [
                        cents(r[field])
                        for field in (
                            "开仓费元",
                            "平仓费元",
                            "开滑点元",
                            "平滑点元",
                            "净额元",
                            "事前风险元",
                            "最差不利变动元",
                        )
                    ]
                    == [a, b, x, z, net, risk, lgr.worst],
                    "TICKET_PRICE",
                )
            gross += g
            fee += a + b
            slip += x + z
            penalty += down
            breach += int(-net > min(100000, cash // 1000))
            over += int(risk > min(100000, cash // 1000))
            cash += net
            n += 1
        require(
            [gross, fee, slip, penalty, cash - START, n, breach, over]
            == [frozen[k] for k in ("gross", "fee", "slip", "penalty", "net", "trades", "breach", "over_cap")],
            "INDEPENDENT_CASH",
        )
        annual = Counter()
        half = Counter()
        peak = current = dd = 0
        for cash_flow, (d, *_) in zip(traces, timeline, strict=True):
            current += cash_flow
            peak = max(peak, current)
            dd = max(dd, peak - current)
            annual[d[:4]] += cash_flow
            half[d[:4] + ("H2" if int(d[5:7]) >= 7 else "H1")] += cash_flow
        require(
            dict(annual) == frozen["annual"] and dict(half) == frozen["halves"] and dd == frozen["dd"], "INTERIM_EQUITY"
        )


def audit():
    report = read(HERE / "evaluation.json.gz")
    studies = {y: read(HERE / "selection" / f"{y}.json.gz") for y in range(2023, 2027)}
    fit = check_fit(studies)
    receipts = defaultdict(list)
    for r in table("trades"):
        receipts[key(r)].append(r)
    years = table("yearly")
    combinations = table("scenarios")
    keys = {(p, q, r) for p in PRODUCTS for q in SCOPES for r in (*POOLS[p], *LedgerKey)}
    require(set(receipts) <= keys and len(keys) == 320, "RECEIPT_KEYS")
    require(len(combinations) == len(keys) * len(CASES) == len({(*key(r), r["情景"]) for r in combinations}), "CASES")
    for row in combinations:
        p, q, k = key(row)
        v = report["results"][q][p]["trials"][k]["metrics"][Variants[row["情景"]]]
        require(
            all(
                cents(row[column]) == v[name]
                for column, name in zip(
                    ("毛利元", "手续费元", "滑点元", "薄量扣减元", "净额元", "日末回撤元"),
                    ("gross", "fee", "slip", "penalty", "net", "dd"),
                    strict=True,
                )
            ),
            "CASH_EXPORT",
        )
    require(
        len(years)
        == len({(*key(r), r["年份"]) for r in years})
        == sum(len(report["results"][q][p]["trials"][k]["metrics"]["base"]["annual"]) for p, q, k in keys),
        "ANNUAL_COVERAGE",
    )
    for y in years:
        p, q, k = key(y)
        m = report["results"][q][p]["trials"][k]["metrics"]
        t = y["年份"]
        require(
            m["base"]["annual"][t] == cents(y["全年净额元"]) == cents(y["上半年元"]) + cents(y["下半年元"]),
            "ANNUAL_CASH",
        )
        require(m["stress"]["annual"][t] == cents(y["全年加压元"]), "STRESS_CASH")
    rolls = []
    pace = src.Pacer()
    for p in PRODUCTS:
        records = read(destination(p))
        for a, b in zip(records, records[1:]):
            if a[1] != b[1]:
                rolls.append((p, b[0], a[1], b[1]))
        data = [(d, s, signals(p, f), g, e) for d, s, f, g, e in records]
        for q in SCOPES:
            for k in (*POOLS[p], *LedgerKey):
                rows = receipts[p, q, k]
                t = report["results"][q][p]["trials"][k]
                check_trades(rows, t["metrics"]["base"])
                inspect(data, p, q, k, t, studies, rows)
            pace.pace()
    require(rolls == [(r["代码"], r["换月交易日"], r["旧合约"], r["新合约"]) for r in table("rolls")], "ROLL_LIST")
    review = read(HERE / "review.json")
    require(
        not review["model_calls"] and not review["order_calls"] and not review["activation"] and review["no_execution"],
        "BOUNDARY",
    )
    return dict(
        accounts=len(keys),
        scenarios=len(combinations),
        yearly=len(years),
        walk_training=fit,
        roll_events=len(rolls),
        base_tickets=sum(map(len, receipts.values())),
    )


if __name__ == "__main__":
    print(audit())
