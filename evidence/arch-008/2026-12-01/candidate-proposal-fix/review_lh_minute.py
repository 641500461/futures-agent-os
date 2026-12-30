"""Independent arithmetic/time review; no data retrieval or production access."""

import csv
import json
import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

H = Path(__file__).resolve().parent
source = Path(".runtime/pork-imbalance-20261201/lh2701-serial-1m.csv")
result_path = Path("/tmp/lh-minute-independent-result.json")
original = Path(".runtime/pork-imbalance-20261201/lh-minute-result.json")
p = json.loads(result_path.read_text())
assert p == json.loads(original.read_text())
spec = json.loads((H / "lh-minute-protocol.json").read_text())
bars = {}
for r in csv.DictReader(source.open()):
    t = datetime.fromtimestamp(int(r["datetime"]) // 10**9, timezone.utc).astimezone(ZoneInfo("Asia/Shanghai"))
    bars[t] = {k: D(r[k]) for k in ("open", "high", "low", "close")}
checked = 0
for key, trades in p["trades"].items():
    family, extra, period = key.split("/")
    penalty = D(5) * (1 + int(extra))
    total = D(0)
    prior_exit = None
    for tr in trades:
        sign = 1 if tr["side"] == "LONG" else -1
        t = datetime.fromisoformat(tr["entry_at"])
        ex = datetime.fromisoformat(tr["exit_bar_start"])
        assert t.date().isoformat() in p["periods"][period]
        assert prior_exit is None or t > prior_exit
        prior_exit = ex
        signal = [bars[t - timedelta(minutes=i)] for i in range(1, 6)]
        stop = min(b["low"] for b in signal) - 5 if sign == 1 else max(b["high"] for b in signal) + 5
        close = signal[0]["close"]
        target = close + sign * 2 * sign * (close - stop)
        assert D(tr["stop"]) == stop and D(tr["target"]) == target
        raw = bars[t]["open"]
        entry = raw + sign * penalty
        assert sign * (raw - stop) > 0 and 2 * sign * (entry - close) <= sign * (close - stop)
        assert entry == D(tr["entry"]) and t.minute % 5 == 0

        def fee(a, b):
            return D(16) * (a + b) * D("0.00020")

        risk = sign * (entry - (stop - sign * penalty)) * 16 + fee(entry, stop - sign * penalty)
        assert risk == D(tr["modelled_initial_loss"]) and risk <= 1000
        # Recompute first barrier and 20-minute/session bound from raw CSV.
        phase_end = next(
            datetime.fromisoformat(f"{t.date()}T{b}").replace(tzinfo=t.tzinfo)
            for a, b in spec["phase_intervals_shanghai"]
            if a <= t.strftime("%H:%M") < b
        )
        last = min(t + timedelta(minutes=19), phase_end - timedelta(minutes=1))
        u = t
        while u <= last:
            b = bars[u]
            stopped = b["low"] <= stop if sign == 1 else b["high"] >= stop
            targeted = b["high"] >= target + 5 if sign == 1 else b["low"] <= target - 5
            if stopped:
                base = min(b["open"], stop) if sign == 1 else max(b["open"], stop)
                reason = "stop"
                break
            if targeted:
                base = target
                reason = "target"
                break
            if u == last:
                base = b["close"]
                reason = "time"
                break
            u += timedelta(minutes=1)
        exit_ = base - sign * penalty
        assert u == ex and exit_ == D(tr["exit"]) and reason == tr["reason"]
        net = sign * (exit_ - entry) * 16 - fee(entry, exit_)
        assert net == D(tr["net"])
        total += net
        checked += 1
    assert str(total.quantize(D(".01"))) == p["runs"][key]["all"]["net_cny"]
summary = dict(
    status="ACCEPT_EXPLORATORY_MINUTE_SCREEN_ONLY",
    actual_model="NOT_EXPOSED",
    actual_reasoning_effort="NOT_EXPOSED",
    requested_route="GPT-6.1 Sol/medium",
    exact_rerun=True,
    independently_recomputed_trades=checked,
    checks=[
        "raw CSV entry/structure/target",
        "one-lot admission costs",
        "first conservative intrabar barrier",
        "expiry/session boundary",
        "directional net and aggregate",
        "no same-bar position overlap",
    ],
    limitations=[
        "Historical downloaded finalized bars assume availability at bar end; actual publication timestamps and revisions unavailable.",
        "44 complete observed days, not independently exchange-calendar certified span; wholly absent dates cannot be detected by minute-grid check.",
        "Chronological later half is a validation segment, not proven blind held-out or prospective out-of-sample.",
        "Current governed fee assumed constant historically; 1000 CNY fixed protocol cap is not reconstructed historical available risk.",
        "One tick per side spread assumption is not observed historical bid/ask.",
        "Stress arms change admitted trade populations; cannot interpret net difference solely as same-trade cost sensitivity.",
        "Two extra tick arms admit zero trades, so zero net is inactivity rather than robustness.",
        "Negative results reject these specific fixed minute-price hypotheses under assumptions; do not prove all LH strategies unprofitable.",
    ],
    hashes={
        str(x): hashlib.sha256(x.read_bytes()).hexdigest()
        for x in (source, H / "lh-minute-protocol.json", H / "lh_minute_replay.py", original)
    },
)
(H / "lh-minute-independent-review.json").write_text(json.dumps(summary, indent=2) + "\n")
print(json.dumps(summary, indent=2))
