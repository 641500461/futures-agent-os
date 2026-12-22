"""Exercise actual pinned source rows and both complete immutable rule releases."""

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from futures_agent_os.adapters.pilot_startup_registry import pilot_startup_registry
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.reference_market_data import ContractRuleResolver
from futures_agent_os.shared_kernel import Failure, RecordedAt, TradingDate


def verify(runtime, evidence):
    rows = [item["row"] for item in json.loads((evidence / "source-current.json").read_text())]
    sources = {item["instrument_id"]: item for item in rows}
    before = (evidence / "before/rules-v1.json").read_bytes()
    old = json.loads(before)
    new = json.loads((runtime / "rules.json").read_bytes())
    assert old["rules"][0] == new["rules"][0]
    prior, current = old["rules"][1], new["rules"][1]
    assert old["release_version"] == prior["version"] == 1
    assert new["release_version"] == current["version"] == 2
    assert new["schema_version"] == old["schema_version"]
    assert {k for k in prior if prior[k] != current[k]} == {"effective", "provenance", "last_trading_date", "version"}
    assert current["effective"] == {"from": "2026-11-16", "until": prior["effective"]["until"]}
    assert current["provenance"]["source_published_at"] is None
    assert (prior["last_trading_date"], current["last_trading_date"]) == ("2027-01-14", "2027-01-15")
    now = datetime.now(UTC)
    observed = RecordedAt.from_datetime(now)
    with TemporaryDirectory() as temp:
        old_runtime = Path(temp)
        (old_runtime / "rules.json").write_bytes(before)
        try:
            pilot_startup_registry(old_runtime, read_identity=sources.__getitem__, clock=lambda: now)
        except ValueError as error:
            assert str(error) == "pilot static catalog expiry differs from active contract"
        else:
            raise AssertionError("expected v1 conflict")
        past_sources = {k: dict(v) for k, v in sources.items()}
        past_sources["DCE.i2701"]["expire_datetime"] = 1799910000.0
        # Retained Nov11 release and old expiry remain reproducible after correction.
        hist_time = datetime(2026, 11, 12, 3, tzinfo=UTC)
        hist = RecordedAt.from_datetime(hist_time)
        historic, _ = pilot_startup_registry(
            old_runtime, read_identity=past_sources.__getitem__, clock=lambda: hist_time
        )
        historic_rules = load_tq_contract_rule_registry(
            old_runtime / "rules.json", instrument_registry=historic, as_of=hist
        )
        old_i = historic.resolve("DCE.i2701", hist).target
        result = ContractRuleResolver(historic_rules).resolve(old_i, TradingDate.parse("2026-11-12"), hist)
        assert result.rule.version == 1 and str(result.rule.last_trading_date) == "2027-01-14"
    registry, readbacks = pilot_startup_registry(runtime, read_identity=sources.__getitem__, clock=lambda: now)
    assert len(readbacks) == 2 and all(not r["execution_authority"] for r in readbacks)
    rules = load_tq_contract_rule_registry(runtime / "rules.json", instrument_registry=registry, as_of=observed)
    for symbol, want in (("DCE.lh2701", 1), ("DCE.i2701", 2)):
        instrument = registry.resolve(symbol, observed).target
        result = ContractRuleResolver(rules).resolve(instrument, TradingDate.parse("2026-11-16"), observed)
        assert result.registry_release_version == 2 and result.rule.version == want
        assert str(result.rule.effective.effective_until) == "2026-12-11"
        if want == 2:
            before_read = RecordedAt.from_datetime(
                datetime.fromisoformat(current["provenance"]["acquired_at"]) - timedelta(seconds=1)
            )
            assert isinstance(
                ContractRuleResolver(rules).resolve(instrument, TradingDate.parse("2026-11-16"), before_read), Failure
            )
            assert str(result.rule.last_trading_date) == "2027-01-15"
    return {
        "current_release": 2,
        "version_by_instrument": {"DCE.LH2701": 1, "DCE.I2701": 2},
        "original_release_replay": True,
        "corrected_rule_invisible_before_acquisition": True,
        "contract_identity_without_execution_authority": True,
    }
