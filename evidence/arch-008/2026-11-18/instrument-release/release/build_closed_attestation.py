"""Match actually acquired provider metadata to exact original ordinary-run hashes."""

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
SH = ZoneInfo("Asia/Shanghai")


def build():
    source_path = ROOT / ".runtime/arch008-minute-bars/source-calendar-metadata.json"
    current = json.loads(source_path.read_text())
    rows = json.loads((HERE / "closed-commitments-raw.json").read_text())
    rules = json.loads((ROOT / ".runtime/maint003/rules.json").read_text())["rules"]
    result = []
    for row in rows:
        content = row["content"]
        instrument = content["instrument"]
        day = content["trading_date"]
        assert day == "2026-11-18" and row["claim"]["generation"] == 9
        assert row["claim"]["config_version"] == "2fda451dc8df7ce909ef2f1c59991ef044d621b1a62f248669e05a1c402ee0b9"
        template = current["periods"][instrument]
        rule = next(r for r in rules if r["actual_contract"].upper() == instrument)
        assert sorted((s["opens_at"], s["closes_at"]) for s in rule["sessions"]) == sorted(
            tuple(x) for x in template["day"] + template["night"]
        )
        midnight = datetime.fromisoformat(day).replace(tzinfo=SH)

        def bound(clock):
            h, m, s = map(int, clock.split(":"))
            return (midnight + timedelta(hours=h, minutes=m, seconds=s)).isoformat()

        # Old startup used the provider's explicit inclusive today..today+10
        # calendar slice. Compare that exact subset of the newly acquired table.
        calendar_rows = [
            pair for pair in current["rows"] if day <= pair[0] <= (midnight + timedelta(days=10)).date().isoformat()
        ]
        identity = {
            "schema_version": "observed-source-periods-v2",
            "actual_contract": rule["actual_contract"],
            "quote_source_ref": "tqsdk:quote:v1",
            "variety": ["DCE", instrument[4:-4]],
            "trading_date": day,
            "source_period_templates": template,
            "day_periods": [[bound(a), bound(b)] for a, b in template["day"]],
            "observed_night_periods": [],
            "dated_source": {"source_ref": current["date_source_ref"], "rows": calendar_rows},
        }
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        assert (
            content["calendar_source_ref"]
            == "tqsdk:quote:observed-source-periods-v2:" + digest + ":" + current["date_source_ref"]
        ), (instrument, "SOURCE_PERIOD_HASH_MISMATCH")
        result.append(
            {
                "instrument": instrument,
                "run_id": row["run_id"],
                "artifact_sha256": row["content_sha256"],
                "product_source_ref": content["calendar_source_ref"],
                "original_recorded_at": row["recorded_at"],
                "source_periods": identity,
            }
        )
    assert {x["instrument"] for x in result} == {"DCE.I2701", "DCE.LH2701"}
    return {
        "kind": "SESSION_METADATA_ONLY",
        "execution_readiness": "NOT_CERTIFIED",
        "provider_calendar_acquired_at": current["date_acquired_at"],
        "provider_metadata_acquired_at": current["metadata_acquired_at"],
        "source_published_at": None,
        "source_metadata_path": str(source_path),
        "source_metadata_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
        "product_calendar_commitments": result,
    }


if __name__ == "__main__":
    (HERE / "dated-session-match.json").write_text(json.dumps(build(), indent=2) + "\n")
