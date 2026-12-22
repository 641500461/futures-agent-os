"""Read two pinned contracts' static quote fields and the near-delivery source calendar."""

from datetime import UTC, date, datetime
from pathlib import Path
import json
from futures_agent_os.adapters.tqsdk_quotes import _sdk_api, load_tq_credentials
from futures_agent_os.adapters.pilot_startup_registry import PILOT_SYMBOLS
from futures_agent_os.adapters.tqsdk_session_status import fetch_tq_trading_days


def main():
    creds = load_tq_credentials(Path(".runtime/tqsdk.toml"))
    api = _sdk_api(*creds)
    items = []
    try:
        for symbol in PILOT_SYMBOLS:
            quote = api.get_quote(symbol)
            items.append(
                {
                    "symbol": symbol,
                    "source_quote_time": quote.datetime,
                    "instrument_id": quote.instrument_id,
                    "expire_datetime": quote.expire_datetime,
                    "acquired_at": datetime.now(UTC).isoformat(),
                }
            )
    finally:
        api.close()
    result = {"static_quote_metadata": items}
    try:
        calendar = fetch_tq_trading_days(
            start_date=date(2027, 1, 1), end_date=date(2027, 1, 15), account=creds[0], password=creds[1]
        )
        result["calendar"] = [{"date": str(day), "trading": open_} for day, open_ in calendar.rows]
    except Exception as error:
        result["calendar_error_type"] = type(error).__name__
    (Path(__file__).parent / "source-corroboration.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(type(error).__name__)
        raise SystemExit(1) from None
