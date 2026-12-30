"""Verify dated continuous-session metadata against each real g7 product hash."""

from datetime import datetime, timedelta, time
from pathlib import Path
from zoneinfo import ZoneInfo
import hashlib
import json

HERE = Path(__file__).resolve().parent
SH = ZoneInfo("Asia/Shanghai")


def make_attestation():
    days = json.loads((HERE / "dated-days.json").read_bytes())
    metadata = json.loads(Path(".runtime/maint003/live-metadata.json").read_bytes())
    rules = json.loads(Path(".runtime/maint003/rules.json").read_bytes())["rules"]
    saved = sorted((HERE.parent / "release/execution").glob("source-check-*.json"))[-1]
    refs = json.loads(saved.read_bytes())["sources"]
    found = []
    for row in refs:
        data = row["content"]
        instrument = data["instrument"]
        raw = next(v for k, v in metadata.items() if k.upper() == instrument)
        symbol = raw["instrument_id"]
        template = raw["trading_time"]
        trade_date = data["trading_date"]
        observed = datetime.fromisoformat(data["quote_records"][0]["event_time"]).astimezone(SH)
        assert trade_date == "2026-11-16" and observed.date().isoformat() == trade_date
        assert observed.time() >= time(13, 30) and observed.time() < time(15)
        assert row["claim"]["generation"] == 7 and row["claim"]["decision_scope"] == "main-lh-i-simulation"
        assert row["claim"]["config_version"] == "8ed7fff5ee3692de30c74ae48e5ac37e03b75a48903df2dd94eed5c872271119"
        assert dict(days["rows"])[trade_date] is True
        midnight = observed.replace(hour=0, minute=0, second=0, microsecond=0)

        def bound(t):
            h, m, s = map(int, t.split(":"))
            return (midnight + timedelta(hours=h, minutes=m, seconds=s)).isoformat()

        identity = {
            "schema_version": "observed-source-periods-v2",
            "actual_contract": symbol,
            "quote_source_ref": "tqsdk:quote:v1",
            "variety": ["DCE", symbol[4:-4].upper()],
            "trading_date": trade_date,
            "source_period_templates": template,
            "day_periods": [[bound(start), bound(end)] for start, end in template["day"]],
            "observed_night_periods": [],
            "dated_source": {"source_ref": days["source_ref"], "rows": days["rows"]},
        }
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        actual = data["calendar_source_ref"]
        recomputed = "tqsdk:quote:observed-source-periods-v2:" + digest + ":" + days["source_ref"]
        assert recomputed == actual, (instrument, "PRODUCT_PERIOD_HASH_MISMATCH")
        rule = next(r for r in rules if r["actual_contract"] == symbol)
        assert sorted((s["opens_at"], s["closes_at"]) for s in rule["sessions"]) == sorted(
            tuple(x) for x in template["day"] + template["night"]
        )
        found.append(
            {
                "instrument": instrument,
                "run_id": row["run_id"],
                "artifact_sha256": row["content_sha256"],
                "product_source_ref": actual,
                "g7_source_recorded_at": row["recorded_at"],
                "source_periods": identity,
            }
        )
    assert len(found) == 2 and {x["instrument"] for x in found} == {"DCE.I2701", "DCE.LH2701"}
    return {
        "kind": "SESSION_METADATA_ONLY",
        "source_read": saved.name,
        "provider_calendar_acquired_at": days["acquired_at"],
        "source_published_at": None,
        "product_calendar_commitments": found,
        "execution_readiness": "NOT_CERTIFIED",
    }


if __name__ == "__main__":
    result = make_attestation()
    (HERE / "dated-session-match.json").write_text(json.dumps(result, indent=2) + "\n")
    print([(r["instrument"], r["product_source_ref"]) for r in result["product_calendar_commitments"]])
