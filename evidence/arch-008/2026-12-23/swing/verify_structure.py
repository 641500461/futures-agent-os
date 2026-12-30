"""Independent lookup of the first affordable open, cash and matched close for every structure experiment."""

from collections import Counter, defaultdict
from swing_base import START, PRODUCTS, NAMES, YEARS, read, require
from swing_paths import Result
from swing_labels import REASONS
from verify_swing import cents, table, min_of
from structure_book import SOURCE, OUTCOME, RULES, ALL_CASES
from structure_export import CAPTIONS


def measure(p, v, case):
    r = Result(*v)
    size = 2 if case in ("double", "stress", "combined") else 1
    scale = (4 if p == "DCE.i" else 2) if case in ("stress", "combined") else 1
    x, y = (r.opening2, r.closing2) if size == 2 else (r.opening, r.closing)
    gross = sum(r.marks)
    fee = (x + y) * scale
    slip = (r.in_tick + r.out_tick) * size
    net = gross - fee - slip
    tax = max(net, 0) if case == "thin" and r.thin else 0
    changes = list(r.marks)
    changes[0] -= x * scale + size * r.in_tick
    changes[-1] -= y * scale + size * r.out_tick + tax
    require(sum(changes) == net - tax, "STRUCT_ALTERNATE")
    return [gross, fee, slip, tax, net - tax], changes


def cross_check(p, records, key, case, book, rows):
    flavor = (
        case if case in ("reverse", "shorter", "longer", "delay", "flat") else "delay" if case == "combined" else "base"
    )
    dates = [record[0] for record in records]
    tally = Counter()
    flow = Counter()
    deltas = [0] * len(records)
    saved = START
    occupied = set()
    n = 0
    for i, (day, s, _, setups) in enumerate(records):
        for t, rule, d, risk, margin, variants in setups:
            if key != rule:
                continue
            flow["signals"] += 1
            if i in occupied:
                flow["occupied"] += 1
                continue
            cap = min(100000, saved // 1000)
            if risk > cap:
                flow["budget"] += 1
                continue
            if margin > saved:
                flow["capital"] += 1
                continue
            event = variants[flavor]
            if isinstance(event, str):
                flow[event] += 1
                continue
            flow["trades"] += 1
            leg = Result(*event)
            values, moves = measure(p, event, case)
            j = i + len(moves) - 1
            ids = set(range(i, j + 1))
            require(not ids & occupied and dates[i][:4] == dates[j][:4], "STRUCT_TICKET_SEQUENCE")
            occupied.update(ids)
            deltas[i : j + 1] = moves
            tally.update(dict(zip(("gross", "fee", "slip", "penalty", "net"), values, strict=True)))
            tally["breach"] += int(-values[-1] > cap)
            if case == "base":
                r = rows[n]
                require(
                    (r["合约"], r["方向"], r["开仓交易日"], r["平仓交易日"], r["退出"])
                    == (s, "多" if d == 1 else "空", day, dates[j], REASONS[leg.reason]),
                    "STRUCT_TICKET",
                )
                require(
                    (min_of(r["开仓时刻"]), min_of(r["平仓时刻"])) == (leg.start_minute, leg.end_minute), "STRUCT_CLOCK"
                )
                require(
                    [
                        cents(r[k])
                        for k in (
                            "入场前权益元",
                            "风险上限元",
                            "事前风险元",
                            "预留资金元",
                            "毛额元",
                            "手续费元",
                            "滑点元",
                            "净额元",
                            "退出后权益元",
                        )
                    ]
                    == [saved, cap, risk, margin, *values[:3], values[-1], saved + values[-1]],
                    "STRUCT_MONEY",
                )
                tally["matched"] += measure(p, variants["flat"], "base")[0][-1]
            saved += values[-1]
            n += 1
    expected = book["metrics"][case]
    yearly = Counter()
    peak = value = START
    dd = 0
    for day, change in zip(dates, deltas, strict=True):
        value += change
        peak = max(value, peak)
        dd = max(dd, peak - value)
        yearly[day[:4]] += change
    require(all(tally[k] == expected[k] for k in ("fee", "slip", "penalty", "gross", "net", "breach")), "STRUCT_TOTAL")
    require(
        (saved, dd, n, dict(yearly)) == (value, expected["dd"], expected["trades"], expected["annual"]), "STRUCT_CROSS"
    )
    if case == "base":
        require(n == len(rows) and dict(flow) == book["flow"], "STRUCT_FLOW")
        require(tally["matched"] == book["paired"].get("flat_net", 0), "STRUCT_MATCHED")


def read_key(row):
    p, k = row["代码"], row["标识"]
    require(row["品种"] == NAMES[p] and row["规则"] == RULES[k], "STRUCT_LABEL")
    return p, k


def audit():
    raw = read(SOURCE)["years"]
    output = read(OUTCOME)
    require(
        not output["eligible"] and output["joint"] == 330 and output["status"] == "EXPLORATORY", "NOT_FOR_PROMOTION"
    )
    rows = defaultdict(list)
    for rec in table("structure-trades"):
        rows[read_key(rec)].append(rec)
    main = {read_key(row): row for row in table("structure")}
    tests = {(*read_key(row), row["情景"]): row for row in table("structure-cases")}
    require(len(main) == len(RULES) * len(PRODUCTS) and len(tests) == len(main) * len(ALL_CASES), "STRUCT_TABLES")
    for p in PRODUCTS:
        records = [r for y in YEARS for r in raw[str(y)]["receipts"][p]]
        for k in RULES:
            book = output["results"][p][k]
            anchor = main[p, k]
            require(
                cents(anchor["相同开仓日内元"]) + cents(anchor["相同开仓隔夜增量元"])
                == cents(anchor["净额元"])
                == book["metrics"]["base"]["net"],
                "STRUCT_PAIRED",
            )
            for case in ALL_CASES:
                cross_check(p, records, k, case, book, rows[p, k])
                csv = tests[p, k, CAPTIONS[case]]
                metric = book["metrics"][case]
                require(
                    cents(csv["净额元"]) == metric["net"] == sum(cents(csv[str(y)]) for y in YEARS), "STRUCT_ANNUAL"
                )
    return dict(accounts=len(main), cases=len(tests), tickets=sum(map(len, rows.values())))


if __name__ == "__main__":
    print(audit())
