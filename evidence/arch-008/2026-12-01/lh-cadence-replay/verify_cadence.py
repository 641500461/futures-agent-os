"""Independently reconstruct research detections, TTL and repriced L1 paths."""

from bisect import bisect_left, bisect_right
from collections import Counter
import csv
from datetime import datetime
from decimal import Decimal as D
from hashlib import sha256
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
NS = 10**9
MIN = 60 * NS


def ns(value):
    return int(datetime.fromisoformat(value).timestamp()) * NS


def timestamp(day, clock):
    return ns(f"{day}T{clock}+08:00")


def full_book(source):
    raw = {}
    with source.open() as stream:
        for row in csv.DictReader(stream):
            event = int(row["datetime"])
            assert event not in raw
            sides = {}
            for name in ("bid", "ask"):
                price, quantity = (D(row[f"{name}_{field}1"]) for field in ("price", "volume"))
                if price.is_finite() and quantity.is_finite() and price > 0 and price % 5 == 0 and quantity >= 1:
                    sides[name] = (price, quantity)
                else:
                    sides[name] = None
            raw[event] = sides
    return raw


def book_side(sides):
    if not sides["bid"] or not sides["ask"]:
        return None
    bid, bid_qty = sides["bid"]
    ask, ask_qty = sides["ask"]
    if bid >= ask:
        return None
    delta = bid_qty - ask_qty
    return ((delta > 0) - (delta < 0)) if 5 * abs(delta) >= bid_qty + ask_qty else 0


def fixed_reach(raw, marks, stage, signal, phase_end, source_side):
    if stage == "main_3m_frozen":
        return "OPPORTUNITY_EXPIRED"
    if phase_end - signal <= 11 * MIN:
        return "PHASE_OPPORTUNITY_EXPIRED"
    fast = stage == "quick_1s_frozen"
    first_time = signal + (NS if fast else 3 * MIN)
    deadline = signal + 30 * NS if fast else first_time + 30 * NS
    for i in range(bisect_left(marks, first_time), bisect_right(marks, deadline)):
        time = marks[i]
        if time >= phase_end:
            break
        sides = raw[time]
        actual_side = book_side(sides)
        if actual_side is None:
            continue
        if phase_end - time <= 10 * MIN:
            return "PHASE_OPPORTUNITY_EXPIRED"
        if not fast and actual_side != source_side:
            return "CONDITION_LOST_AT_APPROVAL"
        if sides["ask"][0] - sides["bid"][0] > 5:
            return "ENTRY_SPREAD_REJECTED"
        return "READY"
    return "NO_FRESH_ENTRY_BOOK_BEFORE_WINDOW_EXPIRY"


def main():
    result_path = HERE / "result.json"
    compact = json.loads(result_path.read_text())
    large = Path(compact["local_only_full_result"]["path"])
    assert sha256(large.read_bytes()).hexdigest() == compact["local_only_full_result"]["sha256"]
    matrix = json.loads(large.read_text())
    assert sha256((HERE / "protocol.json").read_bytes()).hexdigest() == compact["protocol_sha256"]
    for name, hashed in compact["input_sha256"].items():
        assert sha256(Path(name).read_bytes()).hexdigest() == hashed
    input_file = Path(".runtime/pork-imbalance-20261201/lh2701-backtest-ticks.csv")
    raw = full_book(input_file)
    marks = sorted(raw)
    valid = [mark for mark in marks if book_side(raw[mark]) is not None]
    occurrences = []
    for day in compact["periods"]["first"] + compact["periods"]["later"]:
        for opens, closes in (("09:00", "10:15"), ("10:30", "11:30"), ("13:30", "15:00")):
            start, end = timestamp(day, opens), timestamp(day, closes)
            old_side, consecutive = 0, 0
            for instant in range(start, end, MIN):
                index = bisect_right(valid, instant) - 1
                side = 0
                if index >= 0 and valid[index] >= max(start, instant - 30 * NS):
                    side = book_side(raw[valid[index]]) or 0
                if not side or side != old_side:
                    consecutive = int(side != 0)
                    old_side = side
                else:
                    consecutive += 1
                if consecutive == 2:
                    occurrences.append((instant, end, side, (instant - start) % (10 * MIN) == 0))
    actual = [
        (row["decision_ns"], row["phase_end_ns"], row["source_side"], row["captured_10m"])
        for row in matrix["occurrences"]
    ]
    assert occurrences == actual
    approval = {}
    for branch, recorded in matrix["approvals"].items():
        checked = [fixed_reach(raw, marks, branch, instant, end, side) for instant, end, side, _ in occurrences]
        assert checked == [row["status"] for row in recorded]
        approval[branch] = Counter(checked)
        assert approval[branch] == compact["approval_reach"][branch]
    priced = 0
    for label, group in matrix["accounts"].items():
        adverse = D(label.rsplit("/", 1)[1]) * 5
        previous = set()
        total = D(0)
        for row in group["rows"]:
            if row["status"] not in {"CLOSED", "UNRESOLVED"}:
                continue
            assert row["day"] not in previous
            previous.add(row["day"])
            assert D(row["initial_modelled_loss"]) <= 1000
            if row["status"] != "CLOSED":
                continue
            side = row["side"]
            entry = raw[row["entry_ns"]]["ask" if side == 1 else "bid"][0] + side * adverse
            exit_price = raw[row["exit_ns"]]["bid" if side == 1 else "ask"][0] - side * adverse
            actual_net = (side * (exit_price - entry) - D("0.00020") * (entry + exit_price)) * 16
            assert D(row["entry"]) == entry and D(row["exit"]) == exit_price and D(row["net"]) == actual_net
            assert row["exit_ns"] > row["entry_ns"]
            total += actual_net
            priced += 1
        assert total == D(compact["accounts"][label]["summary"]["net_cny"])
    verdict = {
        "status": "ACCEPT_CADENCE_DIAGNOSTIC_ONLY",
        "occurrences": len(occurrences),
        "phase_10minute_captures": sum(row[3] for row in occurrences),
        "approval_statuses": approval,
        "account_path_nets_recomputed": priced,
        "activation_allowed": False,
        "production_writes": 0,
        "actual_model": "NOT_EXPOSED",
        "actual_reasoning_effort": "NOT_EXPOSED",
    }
    assert verdict["occurrences"] == 541 and verdict["phase_10minute_captures"] == 52
    (HERE / "independent-review.json").write_text(json.dumps(verdict, indent=2) + "\n")
    print(json.dumps(verdict))


if __name__ == "__main__":
    main()
