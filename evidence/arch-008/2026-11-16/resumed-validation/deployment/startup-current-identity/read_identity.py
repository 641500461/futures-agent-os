"""Bounded same-scope, read-only static catalog diagnostic. No price feed or trading."""

from datetime import datetime, UTC
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import sys
from futures_agent_os.adapters.pilot_startup_registry import PILOT_SYMBOLS, read_pilot_identity
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials


def main():
    runtime = Path(".runtime/maint003")
    account, password = load_tq_credentials(Path(".runtime/tqsdk.toml"))
    rules = json.loads((runtime / "rules.json").read_text())["rules"]
    result = []
    for symbol in PILOT_SYMBOLS:
        rule = next(r for r in rules if r["actual_contract"] == symbol)
        row = read_pilot_identity(symbol, account=account, password=password)
        result.append(
            {
                "row": row,
                "acquired_at": datetime.now(UTC).isoformat(),
                "catalog_expiry_shanghai": datetime.fromtimestamp(
                    row["expire_datetime"], ZoneInfo("Asia/Shanghai")
                ).isoformat(),
                "rule_last_trading_date": rule["last_trading_date"],
                "rule_version": rule["version"],
            }
        )
    p = Path(__file__).parent / "source-current.json"
    p.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(type(e).__name__)
        sys.exit(1)
