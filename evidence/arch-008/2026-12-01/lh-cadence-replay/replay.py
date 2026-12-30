"""Frozen occurrence/cadence study. No provider/model/product calls."""

from bisect import bisect_left
from collections import Counter
from datetime import datetime, timezone, timedelta
from decimal import Decimal as D
import csv
import hashlib
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = Path(".runtime/pork-imbalance-20261201")
NS = 10**9
T = D(5)
sys.path.insert(0, str(HERE.parent / "candidate-proposal-fix"))
from lh_minute_replay import load, PROTOCOL as SOURCE_PROTOCOL  # noqa: E402 - sibling evidence directory added above
from lh_frozen_tick_replay import opportunities  # noqa: E402 - sibling evidence directory added above

SPEC = json.loads((HERE / "protocol.json").read_text())


def stamp(x):
    return int(x.timestamp()) * NS


def fee(a, b):
    return D(16) * (a + b) * D(".00020")


def net(a, b, side):
    return D(16) * side * (b - a) - fee(a, b)


def fingerprint(v):
    return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def parse(source):
    raw = []
    eligible = []
    prior = 0
    priorid = None
    gaps = 0
    invalid = 0

    def price(row, k, q):
        try:
            p, s = D(row[k]), D(row[q])
        except Exception:
            return None, None
        return (p, s) if p.is_finite() and s.is_finite() and p > 0 and p % T == 0 and s >= 1 else (None, None)

    for r in csv.DictReader(source.open()):
        event, seq = int(r["datetime"]), int(r["id"])
        assert event > prior and (priorid is None or seq > priorid)
        if priorid is not None:
            gaps += seq - priorid - 1
        prior, priorid = event, seq
        bid, bqty = price(r, "bid_price1", "bid_volume1")
        ask, aqty = price(r, "ask_price1", "ask_volume1")
        raw.append((event, bid, ask, bqty, aqty, seq))
        if bid is not None and ask is not None and bid < ask and all(v == int(v) for v in (bid, ask, bqty, aqty)):
            eligible.append((event, int(bid), int(ask), int(bqty), int(aqty)))
        else:
            invalid += 1
    return (
        raw,
        eligible,
        dict(raw_rows=len(raw), eligible_two_sided_rows=len(eligible), noneligible_rows=invalid, sequence_gaps=gaps),
    )


def phases_from_minutes(source):
    days, _ = load(source, json.loads(SOURCE_PROTOCOL.read_text()))
    chosen = {d: p for d, p in days.items() if "2026-11-12" <= d <= "2026-12-01"}
    assert len(chosen) == 14
    phases = [
        (stamp(p[0].start), stamp(p[-1].start + timedelta(minutes=1))) for groups in chosen.values() for p in groups
    ]
    return list(chosen), phases


def occurrences(eligible, phases):
    source = [q for q in eligible if any(a <= q[0] < b for a, b in phases)]
    signals, coverage = opportunities(source, [q[0] for q in source], phases)
    starts = {b: a for a, b in phases}
    out = []
    for decision, end, side, _, streak in signals:
        if streak != 2:
            continue
        day = (
            datetime.fromtimestamp(decision // NS, timezone.utc)
            .astimezone(ZoneInfo("Asia/Shanghai"))
            .date()
            .isoformat()
        )
        out.append(
            dict(
                id=str(decision),
                day=day,
                decision_ns=decision,
                phase_start_ns=starts[end],
                phase_end_ns=end,
                source_side=side,
                captured_10m=(decision - starts[end]) % (600 * NS) == 0,
            )
        )
    return out, dict(coverage, eligible_phase_quotes=len(source))


def approve(occ, raw, times, branch):
    decision, end = occ["decision_ns"], occ["phase_end_ns"]
    delay = 1 if branch == "quick_1s_frozen" else 180
    target = decision + delay * NS
    deadline = decision + 30 * NS if branch != "main_3m_renewed_diagnostic" else target + 30 * NS
    base = dict(
        occurrence_id=occ["id"],
        day=occ["day"],
        decision_ns=decision,
        branch=branch,
        earliest_entry_ns=target,
        entry_deadline_ns=deadline,
    )
    if target > deadline:
        return dict(base, status="OPPORTUNITY_EXPIRED")
    if end - decision <= 11 * 60 * NS:
        return dict(base, status="PHASE_OPPORTUNITY_EXPIRED")
    index = bisect_left(times, target)
    missing = 0
    while index < len(raw) and raw[index][0] <= deadline and raw[index][0] < end:
        event, bid, ask, bq, aq, seq = raw[index]
        if bid is not None and ask is not None and bid < ask:
            break
        missing += 1
        index += 1
    else:
        return dict(base, status="NO_FRESH_ENTRY_BOOK_BEFORE_WINDOW_EXPIRY", missing_entry_books=missing)
    event, bid, ask, bq, aq, seq = raw[index]
    details = dict(
        base,
        entry_ns=event,
        entry_index=index,
        bid=bid,
        ask=ask,
        bid_quantity=bq,
        ask_quantity=aq,
        entry_id=seq,
        missing_entry_books=missing,
    )
    if end - event <= 10 * 60 * NS:
        return dict(details, status="PHASE_OPPORTUNITY_EXPIRED")
    if branch == "main_3m_renewed_diagnostic" and 5 * occ["source_side"] * (bq - aq) < bq + aq:
        return dict(details, status="CONDITION_LOST_AT_APPROVAL")
    if ask - bid > T:
        return dict(details, status="ENTRY_SPREAD_REJECTED")
    return dict(details, status="READY")


def trade(occ, approval, raw, invert, adverse):
    base = dict(
        occurrence_id=occ["id"], day=occ["day"], decision_ns=occ["decision_ns"], approval_status=approval["status"]
    )
    if approval["status"] != "READY":
        return dict(base, status=approval["status"], net=D(0))
    side = -occ["source_side"] if invert else occ["source_side"]
    slip = T * adverse
    entry = (approval["ask"] if side == 1 else approval["bid"]) + side * slip
    stop = entry - side * 4 * T
    target = entry + side * 8 * T
    risk = -net(entry, stop - side * T, side)
    if risk > 1000:
        return dict(base, status="INITIAL_RISK_REJECTED", net=D(0), initial_modelled_loss=risk)
    details = dict(
        base,
        side=side,
        entry_ns=approval["entry_ns"],
        entry_id=approval["entry_id"],
        entry=entry,
        stop=stop,
        target=target,
        initial_modelled_loss=risk,
        missing_liquidations=0,
        first_missing_liquidation_ns=None,
    )
    expiry = approval["entry_ns"] + 600 * NS
    for event, bid, ask, bq, aq, seq in raw[approval["entry_index"] + 1 :]:
        if event >= occ["phase_end_ns"]:
            break
        price = bid if side == 1 else ask
        if price is None:
            details["missing_liquidations"] += 1
            if details["first_missing_liquidation_ns"] is None:
                details["first_missing_liquidation_ns"] = event
            continue
        if side * (price - stop) <= 0:
            reason = "STOP"
        elif side * (price - target) >= 0:
            reason = "TARGET"
        elif event >= expiry:
            reason = "TIME"
        else:
            continue
        exit_ = price - side * slip
        return dict(
            details,
            status="CLOSED",
            exit_ns=event,
            exit_id=seq,
            observed_liquidation=price,
            exit=exit_,
            reason=reason,
            net=net(entry, exit_, side),
        )
    return dict(details, status="UNRESOLVED", exit=None, net=None)


def measures(rows):
    closed = [r for r in rows if r["status"] == "CLOSED"]
    admitted = [r for r in rows if r["status"] in ("CLOSED", "UNRESOLVED")]
    total = peak = draw = D(0)
    for row in closed:
        total += row["net"]
        peak = max(peak, total)
        draw = max(draw, peak - total)
    return dict(
        occurrence_rows=len(rows),
        status_counts=dict(Counter(r["status"] for r in rows)),
        admitted=len(admitted),
        closed=len(closed),
        admitted_days=len({r["day"] for r in admitted}),
        closed_days=len({r["day"] for r in closed}),
        net_cny=total,
        realized_drawdown_cny=draw,
        wins=sum(r["net"] > 0 for r in closed),
        exit_counts=dict(Counter(r["reason"] for r in closed)),
        missing_liquidations=sum(r.get("missing_liquidations", 0) for r in rows),
    )


def account(occs, trades, cadence):
    rows = []
    opened = set()
    halted = False
    for occ, t in zip(occs, trades):
        if cadence == "phase_10minute" and not occ["captured_10m"]:
            continue
        base = dict(occurrence_id=occ["id"], day=occ["day"], net=D(0))
        if halted:
            rows.append(dict(base, status="HALTED_AFTER_UNRESOLVED"))
            continue
        if occ["day"] in opened:
            rows.append(dict(base, status="DAILY_RESEARCH_OPEN_CAP"))
            continue
        rows.append(t)
        if t["status"] in ("CLOSED", "UNRESOLVED"):
            opened.add(occ["day"])
        halted = t["status"] == "UNRESOLVED"
    return dict(summary=measures(rows), rows=rows)


def audit():
    source = ROOT / "lh2701-backtest-ticks.csv"
    minutes = ROOT / "lh2701-serial-1m.csv"
    dates, phases = phases_from_minutes(minutes)
    raw, eligible, source_stats = parse(source)
    occs, coverage = occurrences(eligible, phases)
    times = [q[0] for q in raw]
    approvals = {b: [approve(o, raw, times, b) for o in occs] for b in SPEC["latency_branches"]}
    periods = {"first": dates[:7], "later": dates[7:]}
    accounts = {}
    paths = {}
    paired = {}
    for period, chosen in periods.items():
        ids = [i for i, o in enumerate(occs) if o["day"] in chosen]
        subset = [occs[i] for i in ids]
        for follow in ("follow", "fade"):
            for adverse in (0, 1):
                branchpaths = {}
                for branch in SPEC["latency_branches"]:
                    trips = [
                        trade(o, approvals[branch][i], raw, follow == "fade", adverse) for i, o in zip(ids, subset)
                    ]
                    branchpaths[branch] = trips
                    paths[f"{period}/{branch}/{follow}/{adverse}"] = trips
                    for cadence in SPEC["cadences"]:
                        accounts[f"{period}/{cadence}/{branch}/{follow}/{adverse}"] = account(subset, trips, cadence)
                quick = branchpaths["quick_1s_frozen"]
                slow = branchpaths["main_3m_renewed_diagnostic"]
                both = [(a, b) for a, b in zip(quick, slow) if a["status"] == b["status"] == "CLOSED"]
                paired[f"{period}/{follow}/{adverse}"] = dict(
                    priced_pairs=len(both),
                    quick_net_cny=sum((a["net"] for a, b in both), D(0)),
                    renewed_slow_net_cny=sum((b["net"] for a, b in both), D(0)),
                    caveat="Sameoccurrence independent overlapping counterfactual paths, no dailycap; notaccountreturns ororiginalTTLsurvival.",
                )
    detection = {}
    for period, chosen in periods.items():
        subset = [o for o in occs if o["day"] in chosen]
        captured = sum(o["captured_10m"] for o in subset)
        detection[period] = dict(
            occurrences=len(subset),
            all_minute_captured=len(subset),
            phase_10minute_captured=captured,
            phase_10minute_missed=len(subset) - captured,
            phase_10minute_capture_fraction=str(D(captured) / len(subset)) if subset else None,
        )
    return dict(
        protocol_sha256=hashlib.sha256((HERE / "protocol.json").read_bytes()).hexdigest(),
        activation_allowed=False,
        requested_route="GPT-6.1 Sol/medium",
        actual_model="NOT_EXPOSED",
        actual_reasoning_effort="NOT_EXPOSED",
        input_sha256={
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [source, minutes, HERE.parent / "candidate-proposal-fix/lh-protected-imbalance-protocol.json"]
        },
        periods=periods,
        source_stats=source_stats,
        coverage=coverage,
        detection=detection,
        occurrences=occs,
        approvals=approvals,
        paths=paths,
        accounts=accounts,
        paired_overlapping_counterfactual=paired,
        approval_reach={b: dict(Counter(a["status"] for a in rows)) for b, rows in approvals.items()},
        limits=[
            "Occurrence-only gridcapture doesnotmodelcandidateMainreasoning orbuffered eventtriggers.",
            "Renewed3m condition isseparateresearchdiagnostic, notoriginal30sexpirysurvival.",
            "Qualifiedeligiblequote recurrence ignores laterinvalidquotes perpriorfrozen sampling; rawexitliquidity kept separately.",
            "14days,nonblindedhistoricaldates,eventtimeavailabilityassumption,missinghistoricalbands/queue/ownerparity.",
            "Counterfactual pairedpaths mayoverlap; accountresults imposeone researchopen/day. Noqualification orpromotion.",
        ],
    )


def compact(full, sha):
    out = {k: v for k, v in full.items() if k not in ("occurrences", "approvals", "paths", "accounts")}
    out["occurrences_sha256"] = fingerprint(full["occurrences"])
    out["approvals_sha256"] = {k: fingerprint(v) for k, v in full["approvals"].items()}
    out["paths_sha256"] = {k: fingerprint(v) for k, v in full["paths"].items()}
    out["counterfactual_path_summaries"] = {k: measures(v) for k, v in full["paths"].items()}
    out["accounts"] = {
        k: dict(summary=v["summary"], outcome_path_sha256=fingerprint(v["rows"])) for k, v in full["accounts"].items()
    }
    out["local_only_full_result"] = dict(path=str(ROOT / "lh-cadence-full-result.json"), sha256=sha)
    out["reproduction"] = [
        ".venv/bin/python evidence/arch-008/2026-12-01/lh-cadence-replay/replay.py",
        ".venv/bin/python -m pytest -q evidence/arch-008/2026-12-01/lh-cadence-replay/test_replay.py",
    ]
    return out


if __name__ == "__main__":
    full = audit()
    raw = json.dumps(full, indent=2, default=str) + "\n"
    (ROOT / "lh-cadence-full-result.json").write_text(raw)
    (HERE / "result.json").write_text(
        json.dumps(compact(full, hashlib.sha256(raw.encode()).hexdigest()), indent=2, default=str) + "\n"
    )
    print("detection", full["detection"])
    print("approval_reach", full["approval_reach"])
    for k, v in full["accounts"].items():
        if "/follow/0" in k:
            print(k, json.dumps(v["summary"], default=str))
