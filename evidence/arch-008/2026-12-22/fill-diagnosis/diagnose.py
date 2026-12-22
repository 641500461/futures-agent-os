"""ARCH-008 local observation. Reproduce from the repository root with the local venv."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal as D
import json
from pathlib import Path
import re
from statistics import median
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

from read_funnel import ROOT, CONTRACTS, PAIR, load
import coverage_check as cc
import lh_readback
from price_granularity import geometry, simulation_price_zones
from schedule_check import TEMPLATES

TZ = ZoneInfo("Asia/Shanghai")
dt = datetime.fromisoformat


def role(r, key="strategy"):
    return r["roles"].get(key) or {}


def classify(r):
    scan = r["scan"]
    t = role(r)
    if t:
        if t["status"] != "COMPLETED":
            return (
                "STRATEGY_TIMEOUT" if t.get("failure_code") == "LocalProviderDeadlineExceeded" else "STRATEGY_INVALID"
            )
        if t["decision"] == "CANDIDATE":
            critic = role(r, "pre_trade_critic")
            if critic.get("status") == "COMPLETED":
                return "CRITIC_" + critic["verdict"]
            return "NO_COMPLETED_CRITIC"
        return "STRATEGY_" + t["decision"]
    signal = scan.get("deterministic_entry")
    if signal:
        assert signal.get("candidate") is None
        return signal.get("input_failure") or "RULE_NO_CANDIDATE"
    main = role(r, "main_select")
    if main:
        if main.get("failure_code") == "LocalProviderDeadlineExceeded":
            return "MAIN_TIMEOUT"
        assert main["status"] == "COMPLETED"
        if (scan.get("strategy_data_assessment") or {}).get("status") == "BLOCKED":
            return "MAIN_DATA_BLOCKED"
        return "MAIN_" + main["decision"]
    if scan.get("failure_code"):
        return scan["failure_code"]
    assert (scan.get("strategy_data_assessment") or {}).get("status") == "BLOCKED"
    return "DIRECT_DATA_BLOCKED"


def profile(summaries):
    patterns = dict(
        rounded=r"\bround(?:ed|ing)\b",
        protection=r"stop|protect|invalidat",
        cost=r"cost|fee|charge|slippage|spread",
        loss=r"loss|per.lot|one.lot",
    )
    counts = Counter(dict.fromkeys([*patterns, "cost_and_protection"], 0))
    for note in summaries:
        tags = {k for k, v in patterns.items() if re.search(v, note, re.I)}
        counts.update(tags)
        counts["cost_and_protection"] += {"cost", "protection"} <= tags
    return counts


def scenario(econ, side, entry, exit_, extra):
    assert side in (1, -1) and extra in (0, 1, 2)
    tick, mult = D(econ["tick_size"]), D(econ["multiplier"])
    a, b = entry + side * extra * tick, exit_ - side * extra * tick
    assert min(a, b, tick, mult) > 0
    return (
        (b - a) * side * mult - cc._fee(econ["fees"]["open"], a, mult) - cc._fee(econ["fees"]["close_today"], b, mult)
    )


def paired(books, start, end, econ, side):
    tick = D(econ["tick_size"])
    entry = cc.pick(books, start, 180, min(end, start + timedelta(seconds=300)), tick)
    later = cc.pick(books, start, 600, end, tick)
    if entry is None or later is None:
        return None
    return tuple(cc.mark(entry, later, econ, s, x) > 0 for s in (side, -side) for x in (0, 1))


def in_band(signal, q, scan_end):
    if min(dt(q[k]) for k in ("event_time", "available_time", "as_of")) <= scan_end or dt(q["as_of"]) >= dt(
        signal["expires_at"]
    ):
        return None
    price = D(q["ask_price" if signal["direction"] == "LONG" else "bid_price"])
    return D(signal["entry_lower"]) <= price <= D(signal["entry_upper"])


def observations(items):
    groups = defaultdict(dict)
    for r in items:
        s = r["snap"]
        for q in (s.get("research_quote_window") or {}).get("records", []):
            if cc._quote_suffix_facts(s, cc.DataRequirement("quotes", 60, 1, 90), [q]):
                group = groups[cc.group_id(s)]
                prior = group.setdefault(q["observation_sha256"], q)
                assert prior == q
    return groups


def model_input(r):
    v = role(r)
    return NS(
        run_id=r["scan"]["run_id"],
        symbol=r["symbol"],
        snap=r["snap"],
        status=v.get("status"),
        eligibility=v.get("eligibility"),
        summary=v.get("market"),
        economics=v.get("econ"),
        provider=v.get("provider"),
        raw=v.get("raw"),
        allowed=v.get("allowed"),
        decision=v.get("decision"),
    )


def comparison(items):
    rows = [model_input(r) for r in items]
    original = cc.compare(rows)
    frozen, _, _ = cc.freeze([v for v in rows if v.status == "COMPLETED"])
    books = observations(items)
    result = Counter()
    for identity, cutoff, _, side, econ, _, decision in frozen:
        assert decision == "DEFER"
        marks = paired(books[identity].values(), cutoff, dt(identity[-1]), econ, side)
        if marks is None:
            result["unobserved"] += 1
            continue
        result["observed"] += 1
        a, b, c, d = marks
        assert not (a and c or b and d)
        result["direction_fees"] += a
        result["direction_stress"] += b
        result["opposite_fees"] += c
        result["opposite_stress"] += d
        result["neither_fees"] += not a and not c
        result["neither_stress"] += not b and not d
    primary = original["comparison"]["DEFER"]["by_delay"]["180"]
    assert (result["observed"], result["direction_fees"], result["direction_stress"]) == (
        primary["n"],
        primary["positive"],
        primary["stressed_positive"],
    )
    assert result["observed"] + result["unobserved"] == len(frozen)
    return dict(
        total_same_direction=len(frozen),
        matched=result,
        as_previously_defined=original["comparison"]["DEFER"],
        all_requests_breakdown=original["exclusions_and_eligible"],
    )


def geometry_check(group):
    counts = Counter()
    ranges = []
    for r in group:
        v = role(r)
        if v.get("status") != "COMPLETED":
            continue
        counts["completed"] += 1
        assert v["decision"] == "DEFER" and v["eligibility"] == "DATA_SUFFICIENT" and v["provider"] == "completed"
        assert v["intent_format"] == "ten-simulation-strategy-intent-format/1"
        review = v["review"]
        assert review["owner_facts_status"] == "AVAILABLE" and review["execution_authority"] is False
        capacity = D(review["risk_capacity_cny"]["available_risk"])
        if (
            capacity > 0
            and D(review["risk_limits"]["max_quantity"]) >= 1
            and not any(review["owner_control_observation"].values())
            and not review["account_exposure"]["position_count"]
            and not review["account_exposure"]["pending_order_count"]
        ):
            counts["flat_positive_capacity"] += 1
        s = r["snap"]
        view = cc.simulation_model_summary(s, full_snapshot_ref="local:diagnostic")
        assert view["window_evidence"] == v["win"] and view["review_facts"] == review
        assert view["local_market_summary"] == v["market"] and view["simulation_economics"] == v["econ"]
        w = v["win"]
        if "statistics" not in w:
            counts["two_samples" if w["sample_count"] == 2 else "window_unverified"] += 1
            continue
        counts["statistics"] += 1
        width = D(w["statistics"]["midpoint_range_ticks"])
        ranges.append(width)
        tick = D(v["econ"]["tick_size"])
        a, b = map(D, v["market"]["reference_price_region"])
        assert b - a == 10 * tick
        counts["range_lt_10_ticks"] += width < 10
        side = cc.pressure(v["market"])
        if not side:
            continue
        zones = simulation_price_zones(s)
        if zones["status"] == "UNAVAILABLE":
            continue
        q = s["quote_records"][0]
        assert cc.checked_quote(q, tick) and dt(q["as_of"]) <= dt(s["snapshot_at"])
        assert timedelta(0) <= dt(s["snapshot_at"]) - dt(q["event_time"]) <= timedelta(seconds=30)
        counts["aligned_six_plus"] += 1
        x = geometry(zones, v["econ"], side)
        history = s["research_quote_window"]["records"][:-1]
        entry = D(q["ask_price" if side == 1 else "bid_price"])
        extreme = max(D(h["bid_price"]) for h in history) if side == 1 else min(D(h["ask_price"]) for h in history)
        assert side * (extreme - entry) / tick == x["aligned_distance_ticks"]
        assert not x["fixed_stress"] or x["aligned_stress"]
        counts["no_positive_distance"] += x["aligned_distance_ticks"] <= 0
        for key in ("aligned_covers", "aligned_stress", "fixed_covers", "fixed_stress"):
            counts[key] += x[key]
    return dict(counts=counts, median_range_ticks=str(median(ranges)) if ranges else None)


def inspect_signal(r, books):
    s = r["snap"]
    scan = r["scan"]
    signal = scan["deterministic_entry"]["candidate"]
    side = {"LONG": 1, "SHORT": -1}[signal["direction"]]
    econ = s["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]
    tick = D(econ["tick_size"])
    cutoff = dt(s["snapshot_at"])
    final = dt(str(scan["recorded_at"]))
    worst = D(signal["entry_upper" if side == 1 else "entry_lower"])
    stop, target = D(signal["stop"]), D(signal["target"])
    cap = min(D(s["risk_facts"]["limits"]["single_request_cap"]), D(s["risk_facts"]["available_risk"]))
    losses = [-scenario(econ, side, worst, stop, n) for n in (1, 2)]
    net = scenario(econ, side, worst, target, 1)
    assert losses[0] == D(signal["estimated_stressed_stop_loss_cny"]) and net == D(
        signal["estimated_stressed_target_net_cny"]
    )
    assert cutoff < final < dt(signal["expires_at"]) <= dt(signal["exit_deadline"]) <= dt(s["phase_end"])
    counts = Counter(
        dict.fromkeys(
            [
                "before_expiry",
                "in_band",
                "in_band_trigger_still_true",
                "after_scan_until_exit",
                "target_seen",
                "stop_seen",
            ],
            0,
        )
    )
    for q in books[cc.group_id(s)].values():
        if not cc.checked_quote(q, tick) or min(dt(q[k]) for k in ("event_time", "available_time", "as_of")) <= final:
            continue
        if dt(q["as_of"]) >= dt(signal["exit_deadline"]):
            continue
        px = D(q["bid_price" if side == 1 else "ask_price"])
        counts["after_scan_until_exit"] += 1
        counts["target_seen"] += side * (px - target) >= 0
        counts["stop_seen"] += side * (px - stop) <= 0
        hit = in_band(signal, q, final)
        if hit is not None:
            counts["before_expiry"] += 1
            counts["in_band"] += hit
            counts["in_band_trigger_still_true"] += hit and side * (px - D(signal["trigger"])) >= 0
    return dict(
        created=str(r["created_at"]),
        direction=signal["direction"],
        verdict=role(r, "pre_trade_critic")["verdict"],
        severity=role(r, "pre_trade_critic")["severity"],
        scan_seconds=round((final - cutoff).total_seconds(), 3),
        entry_worst=str(worst),
        stop=str(stop),
        target=str(target),
        estimated_loss_extra_ticks_per_leg=list(map(str, losses)),
        estimated_target_net_one_tick=str(net),
        available_cap=str(cap),
        retained_quotes=counts,
    )


def hog(items, policy):
    records = []
    extra = Counter()
    displayed = Counter()
    observations_by_phase = observations(items)
    details = []
    for r in items:
        scan = r["scan"]
        s = r["snap"]
        sig = scan["deterministic_entry"]
        if scan["decision"] == "NO_TRADE":
            displayed[classify(r)] += 1
        records.append(
            NS(
                run_id=scan["run_id"],
                snap=s,
                signal=sig,
                failure=scan["failure_code"],
                assessment=scan["strategy_data_assessment"],
                assessments=scan["strategy_data_assessments"],
                strategy=role(r).get("decision"),
                verdict=role(r, "pre_trade_critic").get("verdict"),
                created_at=r["created_at"],
                ready=scan["candidate_ready"],
            )
        )
        if sig is None:
            continue
        at = dt(s["snapshot_at"])
        if sig.get("input_failure") == "MISSING_COMPLETED_1M_OR_FIVE_5M_BARS":
            extra["under_25_minutes"] += (at - dt(s["phase_start"])).total_seconds() < 1500
        if sig.get("input_failure") == "STALE_COMPLETED_BAR":
            old = []
            for seconds in (60, 300):
                bar = s["research_bar_series"][str(seconds)]["research_bars"][-1]
                lag = (at - dt(bar["end"])).total_seconds()
                if lag > seconds + 60:
                    old.append(str(seconds))
            assert old
            extra["stale_" + "_".join(old)] += 1
        if sig.get("candidate"):
            details.append(inspect_signal(r, observations_by_phase))
    replay = lh_readback.compare(records, policy)
    replay["not_evaluated"] = Counter(item["reason"] for item in replay["not_evaluated"])
    replay["limits"][-1] = (
        "Rule replays use only each frozen snapshot. Retained quotes after the scan are a separate "
        "descriptive check and do not establish a fill or a trade outcome."
    )
    replay["proposals"] = details
    replay["bar_checks"] = extra
    replay["scan_no_trade_breakdown"] = displayed
    return replay


def schedule(runs, start, end):
    # Template-based exposure to scheduled checks, not a proof of market availability.
    ref = json.loads(
        (ROOT / "evidence/arch-008/2026-12-15/review-evidence/fixtures/provider-metadata.json").read_text()
    )
    dates = dict(ref["calendar_days"])
    observed = Counter()
    for r in runs:
        if r["origin"] != "SCHEDULE":
            continue
        at = dt(r["slot"]).astimezone(TZ)
        if 9 <= at.hour < 23:
            observed[(r["symbol"], at)] += 1
    expected = {}
    day = dt(start).astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    while day < dt(end):
        if dates[day.date().isoformat()]:
            for symbol, template in TEMPLATES.items():
                for phase, periods in template.items():
                    for left, right in periods:

                        def shift(offset):
                            h, m, s = map(int, offset.split(":"))
                            return day + timedelta(hours=h, minutes=m, seconds=s)

                        t = shift(left)
                        while t < shift(right) and t < day + timedelta(hours=23):
                            if dt(start) <= t < dt(end) and 9 <= t.hour < 23:
                                expected[(symbol, t)] = day.date().isoformat() + " " + phase
                            t += timedelta(minutes=10)
        day += timedelta(days=1)
    assert not set(observed) - set(expected)
    metrics = defaultdict(Counter)
    missing = Counter()
    for key, period in expected.items():
        for group in ("all", period):
            x = metrics[group]
            x["slots"] += 1
            x["observed"] += observed[key] > 0
            x["duplicate"] += max(0, observed[key] - 1)
            x["missing_as_of_cutoff"] += not observed[key]
        if not observed[key]:
            missing[key[1].strftime("%Y-%m-%d %H:%M")] += 1
    return dict(
        periods=dict(sorted(metrics.items())), missing_by_time=missing, other_records=len(runs) - sum(observed.values())
    )


def failures(runs):
    groups = defaultdict(list)
    validation = []
    for r in runs:
        for key, v in r["roles"].items():
            if v["status"] == "COMPLETED":
                continue
            if v["failure_code"] == "LocalProviderDeadlineExceeded":
                group = (key, v["availability_issue"], v["timeout_classification"], v["wait_stage"])
                groups[group].append(r["created_at"])
                continue
            assert key == "strategy" and v["failure_code"] == "ValueError"
            raw = json.loads(v["raw"])
            try:
                cc._validate_output(raw, set(v["allowed"]), "strategy")
            except ValueError as exc:
                assert str(exc) == "unknown evidence reference"
                assert raw["research_binding"] == v["binding"]
                validation.append(
                    dict(symbol=r["symbol"], created=str(r["created_at"]), raw=raw["decision"], error=str(exc))
                )
            else:
                raise AssertionError("Expected validation error not reproduced")
    return dict(
        timeouts=[
            dict(
                role=k[0],
                issue=k[1],
                classification=k[2],
                stage=k[3],
                count=len(ts),
                first_run=str(min(ts)),
                last_run=str(max(ts)),
            )
            for k, ts in sorted(groups.items())
        ],
        invalid=validation,
    )


def funnel(items):
    return dict(
        workflows=len(items),
        first_stop=Counter(classify(r) for r in items),
        strategy_called=sum(bool(role(r)) for r in items),
        ready=sum(r["scan"]["candidate_ready"] is True for r in items),
        full_plan_calls=sum("arch007:strategy_plan" in r["roles"] for r in items),
    )


def report(d):
    cfg = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    policy = json.loads(Path(cfg["execution_policy"]).read_text())
    assert set(policy["direct_strategy_instruments"]) == set(CONTRACTS)
    runs = d["runs"]
    assert all(r["workflow"] in ("COMPLETED", "DEFERRED") and r["scan"] and r["snap"] for r in runs)
    by_symbol = {k: [r for r in runs if r["symbol"] == k] for k in PAIR + CONTRACTS}
    direct = [r for r in runs if r["symbol"] in CONTRACTS]
    types = Counter()
    defaults = 0
    daytime = defaultdict(list)
    for r in runs:
        created = dt(str(r["created_at"])).astimezone(TZ)
        if 9 <= created.hour < 15:
            daytime[created.date().isoformat()].append(r)
        if (r["scan"].get("internal_runtime") or {}).get("reason") == "FULL_PLAN_PHASE_REQUIRED":
            defaults += 1
        for k, v in r["roles"].items():
            types[(k, v["implementation_kind"], v["status"], v["model"], v["effort"])] += 1
    return dict(
        scope="ARCH-008 field observation only",
        start=d["start"],
        end_exclusive=d["end"],
        total=funnel(runs),
        sources=Counter(r["origin"] for r in runs),
        workflow=Counter(r["workflow"] for r in runs),
        by_contract={k: funnel(v) for k, v in by_symbol.items()},
        day_window={day: funnel(items) for day, items in daytime.items()},
        direct_eight=funnel(direct),
        model_summary_matches=profile([role(r)["summary"] for r in direct if role(r).get("status") == "COMPLETED"]),
        role_counts=[
            dict(role=k[0], kind=k[1], status=k[2], model=k[3], effort=k[4], n=n)
            for k, n in sorted(types.items(), key=lambda item: str(item[0]))
        ],
        schedule=schedule(runs, d["start"], d["end"]),
        failures=failures(runs),
        default_runtime_reason_count=defaults,
        attribution=d["owner"],
        bar_publications=d["bars"],
        stale_bar_publication_followup=d["timing"],
        hog_replay=hog(by_symbol[PAIR[0]], policy),
        direct_geometry=geometry_check(direct),
        geometry_by_symbol={k: geometry_check(by_symbol[k]) for k in CONTRACTS},
        subsequent_books=comparison(direct),
    )


if __name__ == "__main__":
    print(json.dumps(report(load()), ensure_ascii=False, indent=2, sort_keys=True, default=str))
