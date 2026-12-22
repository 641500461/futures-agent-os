"""One authorized metadata-only calendar read; no quote subscriptions or prices."""

from datetime import date
import json
from pathlib import Path
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials
from futures_agent_os.adapters.tqsdk_session_status import fetch_tq_trading_days


def main():
    a, b = load_tq_credentials(Path(".runtime/tqsdk.toml"))
    days = fetch_tq_trading_days(start_date=date(2026, 11, 16), end_date=date(2026, 11, 26), account=a, password=b)
    with (Path(__file__).parent / "dated-days.json").open("x") as f:
        json.dump(
            {
                "acquired_at": days.acquired_at.isoformat(),
                "source_ref": days.source_ref,
                "source_published_at": None,
                "rows": [[d.isoformat(), v] for d, v in days.rows],
            },
            f,
            indent=2,
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        raise SystemExit(type(err).__name__) from None
