"""Run from repository root. Read actual identity and rules only; no service or DB."""

from datetime import UTC, datetime
import json
from pathlib import Path
import signal

from futures_agent_os.adapters.pilot_startup_registry import pilot_startup_registry, read_pilot_identity
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.shared_kernel import RecordedAt


def main():
    signal.alarm(100)
    runtime = Path(".runtime/maint003")
    account, password = load_tq_credentials(Path(".runtime/tqsdk.toml"))
    registry, sources = pilot_startup_registry(
        runtime, read_identity=lambda symbol: read_pilot_identity(symbol, account=account, password=password)
    )
    now = RecordedAt.from_datetime(datetime.now(UTC))
    rules = load_tq_contract_rule_registry(runtime / "rules.json", instrument_registry=registry, as_of=now)
    mapping = {s["symbol"]: registry.resolve(s["symbol"], now).target.reference_id for s in sources}
    assert all(s["kind"] == "SOURCE_STATIC_IDENTITY_ONLY" for s in sources)
    print(json.dumps({"static_sources": sources, "verified_mapping": mapping, "approved_rule_count": len(rules.rules)}))


if __name__ == "__main__":
    main()
