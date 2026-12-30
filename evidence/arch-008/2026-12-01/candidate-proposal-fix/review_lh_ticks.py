"""Bounded independent source/arithmetic audit; no network or production actions."""

import csv
import json
import sys
import hashlib
from pathlib import Path
from decimal import Decimal as D
from datetime import timedelta, datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lh_frozen_tick_replay as old
import lh_minute_replay as minute

H = Path(__file__).resolve().parent
R = Path(".runtime/pork-imbalance-20261201")
spec = json.loads(minute.PROTOCOL.read_text())
days, _ = minute.load(R / "lh2701-serial-1m.csv", spec)
phases = [
    (old.stamp(p[0].start), old.stamp(p[-1].start + timedelta(minutes=1)))
    for day, groups in days.items()
    if "2026-11-12" <= day <= "2026-12-01"
    for p in groups
]
quotes, coverage, invalid = old.observations(R / "lh2701-backtest-ticks.csv", phases)
times = [q[0] for q in quotes]
signals, counts = old.opportunities(quotes, times, phases)
original = json.loads((R / "lh-frozen-tick-result.json").read_text())
assert original == json.loads(Path("/tmp/lh-frozen-independent.json").read_text())
frozen = json.loads((R / "inputs.json").read_text())["freeze"]
assert old.digest({k: v for k, v in frozen.items() if k != "freeze_sha256"}) == frozen["freeze_sha256"]
owner = "src/futures_agent_os/accounting_settlement/persistent_simulation.py"
assert (
    hashlib.sha256(Path(owner).read_bytes()).hexdigest() == frozen["source_manifest"]["owner_and_research_code"][owner]
)
for name, persist in [("one_observation", False), ("two_consecutive", True)]:
    trips, c, carried = old.replay(quotes, times, signals, persist)
    assert trips == original["arms"][name]["trades"] and dict(c) == original["arms"][name]["counts"]
    assert carried == original["arms"][name]["unclosed"]
    for mult in (1, 2):
        total = D(0)
        wins = 0
        for t in trips:
            if t["exit"] is None:
                continue
            direction = 1 if t["side"] == "LONG" else -1
            gross = direction * (D(t["exit"]) - D(t["entry"])) * 16
            fee = D(".00020") * mult * (D(t["entry"]) + D(t["exit"])) * 16
            net = gross - fee
            total += net
            wins += net > 0
            assert direction * (t["exit"] - t["stop"]) <= 0 and net < 0
        assert str(total) == original["arms"][name]["performance"][str(mult)]["realized_cny"] and wins == 0
protected = json.loads((R / "lh-protected-result.json").read_text())
assert protected == json.loads(Path("/tmp/lh-protected-independent.json").read_text())
book = {q[0]: q for q in quotes}
checked = 0
unresolved = []
for key, value in protected["results"].items():
    extra = int(key.split("/")[-1])
    total = D(0)
    free = -1
    for t in value["trades"]:
        direction = 1 if t["side"] == "LONG" else -1
        q = book[t["open_ns"]]
        assert t["signal_ns"] + 10**9 <= q[0] <= t["signal_ns"] + 30 * 10**9
        assert q[2] - q[1] == 5 and t["signal_ns"] > free
        assert t["entry"] == (q[2] if direction == 1 else q[1]) + direction * 5 * extra
        assert t["stop"] == t["entry"] - direction * 20 and t["target"] == t["entry"] + direction * 40
        if t["exit"] is None:
            assert t is value["trades"][-1]
            unresolved.append(
                dict(
                    arm=key,
                    open_utc=datetime.fromtimestamp(t["open_ns"] / 10**9, timezone.utc).isoformat(),
                    side=t["side"],
                )
            )
            continue
        x = book[t["exit_ns"]]
        px = x[1] if direction == 1 else x[2]
        assert t["exit"] == px - direction * 5 * extra
        net = direction * (t["exit"] - t["entry"]) * 16 - D(".00020") * (t["exit"] + t["entry"]) * 16
        total += net
        free = t["exit_ns"]
        checked += 1
    assert str(total) == value["all"]["realized_cny"]
raw_count = 0
one_side = 0
witness = None
for row in csv.DictReader((R / "lh2701-backtest-ticks.csv").open()):
    raw_count += 1
    if row["ask_price1"] == "nan" and row["bid_price1"] == "10060.0":
        one_side += 1
        stamp = int(row["datetime"])
        t = datetime.fromtimestamp(stamp / 10**9, timezone.utc)
        if t.strftime("%Y-%m-%d %H:%M") == "2026-11-23 06:48" and witness is None:
            witness = row
out = dict(
    status="ACCEPT_RESTRICTED_DIAGNOSTIC_WITH_EXIT_FILTER_LIMITATION",
    requested_route="GPT-6.1 Sol/medium",
    actual_model="NOT_EXPOSED",
    actual_reasoning_effort="NOT_EXPOSED",
    raw_tick_rows=raw_count,
    eligible_two_sided_quotes=len(quotes),
    minute_boundaries=counts["minute_boundaries"],
    eligible_boundaries=counts["eligible_boundaries"],
    observed_dates=len(phases) // 3,
    original_trade_arrays_exact=True,
    original_cli_exact=True,
    frozen_digest_and_original_owner_source_hash_validated=True,
    protected_cli_exact=True,
    independent_protected_closed_trade_arithmetic=checked,
    unresolved_protected=unresolved,
    missing_ask_with_bid10060_rows=one_side,
    raw_one_sided_witness=witness,
    conclusions=[
        "Original fixed stop-only closed losses are mechanically guaranteed by exits, not direct proof of a bad directional predictor.",
        "Original arms142/158 closed and one open must not be equated to complete mark-to-market account performance.",
        "Protected later-half accounts stop at first unresolved Nov23; closed stats are prefixes, never full seven-day simulation.",
        "Global two-sided filtering hides bid-only liquidity: LONG fade unresolved is a conservative complete-book gate limitation, not proof no executable bid.",
        "SHORT follow cannot buy back from absent ask without inventing liquidity; keep unresolved.",
        "Provider event time assumes availability; downloaded playback is not original retained live stream.",
        "14 dates below registered20, I arm absent, realized drawdown omits mark-to-market; no registration completion or promotion.",
    ],
    input_and_code_sha256={
        str(f): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in [
            R / "lh2701-backtest-ticks.csv",
            R / "inputs.json",
            R / "lh-frozen-tick-result.json",
            R / "lh-protected-result.json",
            H / "lh_frozen_tick_replay.py",
            H / "lh_protected_imbalance.py",
        ]
    },
)
(H / "lh-tick-independent-review.json").write_text(json.dumps(out, indent=2) + "\n")
print(json.dumps(out, indent=2))
