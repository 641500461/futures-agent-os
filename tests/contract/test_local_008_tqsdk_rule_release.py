"""Complete TqSdk rule releases are explicit, exact, and fail closed."""

from datetime import UTC, datetime
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry, single_rule_capture_map
from futures_agent_os.adapters.tqsdk_dynamic_rule_release import load_tq_dynamic_rule_release
from futures_agent_os.adapters.grok_simulation_runtime import TqCaptureSource
from futures_agent_os.shared_kernel import RecordedAt
from futures_agent_os.shared_kernel import TradingDate


_ACQUIRED = datetime(2026, 9, 18, 7, 0, tzinfo=UTC)
_AS_OF = RecordedAt.from_datetime(datetime(2026, 9, 18, 7, 0, 1, tzinfo=UTC))


def _candidate() -> TqContractMetadataCandidate:
    return TqContractMetadataCandidate(
        "KQ.m@DCE.i",
        "DCE.i2701",
        datetime(2026, 9, 18, 6, 59, 59, tzinfo=UTC),
        _ACQUIRED,
        Decimal("0.5"),
        1,
        100,
        Decimal("650"),
        Decimal("750"),
        1,
        datetime(2027, 1, 14, tzinfo=UTC),
        (("day", "09:00:00", "15:00:00"),),
    )


def _payload(actual_contract: str = "DCE.i2701") -> dict[str, object]:
    return {
        "schema_version": "tqsdk-contract-rule-release-v1",
        "release_version": 1,
        "rules": [
            {
                "actual_contract": actual_contract,
                "version": 1,
                "effective": {"from": "2026-08-01", "until": "2027-02-01"},
                "provenance": {
                    "source_ref": "evidence://operator/rules/v1",
                    "acquired_at": "2026-09-18T07:00:00Z",
                    "source_published_at": "2026-09-18T06:00:00Z",
                    "source_revision": "rules-v1",
                },
                "multiplier": {"amount": "100", "unit": "tonne/lot", "scale": 0},
                "tick_size": {"amount": "0.5", "currency": "CNY", "unit": "CNY/tonne", "scale": 1},
                "minimum_order_quantity": {"amount": "1", "unit": "lot", "scale": 0},
                "margin": {
                    "initial": {"value": "0.20", "scale": 2},
                    "maintenance": {"value": "0.15", "scale": 2},
                },
                "fees": {
                    "open": {
                        "basis": "PER_LOT",
                        "per_lot": {"amount": "10.00", "currency": "CNY", "scale": 2},
                        "notional_rate": None,
                    },
                    "close": {
                        "basis": "PER_LOT",
                        "per_lot": {"amount": "10.00", "currency": "CNY", "scale": 2},
                        "notional_rate": None,
                    },
                    "close_today": {
                        "basis": "PER_LOT",
                        "per_lot": {"amount": "10.00", "currency": "CNY", "scale": 2},
                        "notional_rate": None,
                    },
                },
                "price_limits": {
                    "lower": {"amount": "650.0", "currency": "CNY", "unit": "CNY/tonne", "scale": 1},
                    "upper": {"amount": "750.0", "currency": "CNY", "unit": "CNY/tonne", "scale": 1},
                },
                "sessions": [{"name": "DAY", "opens_at": "09:00:00", "closes_at": "15:00:00"}],
                "last_trading_date": "2027-01-14",
                "delivery_restrictions": {
                    "new_open_forbidden_from": "2027-01-10",
                    "close_only_from": "2027-01-14",
                },
                "limits": {
                    "max_open_position": {"amount": "5000", "unit": "lot", "scale": 0},
                    "max_daily_open_quantity": {"amount": "1000", "unit": "lot", "scale": 0},
                    "max_daily_close_quantity": {"amount": "5000", "unit": "lot", "scale": 0},
                },
                "offset_rules": {"open_allowed": True, "close_allowed": True, "close_today_allowed": False},
            }
        ],
    }


def test_complete_rule_release_loads_and_binds_exact_contract(tmp_path) -> None:
    candidate = _candidate()
    instruments = build_tq_instrument_registry((candidate,))
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(_payload()), encoding="utf-8")
    registry = load_tq_contract_rule_registry(path, instrument_registry=instruments, as_of=_AS_OF)
    assert registry.release_version == 1
    assert len(registry.rules) == 1
    assert registry.rules[0].instrument.reference_id == "DCE.I2701"
    assert registry.rules[0].multiplier.unit == "tonne/lot"
    assert single_rule_capture_map(registry) == {"DCE.I2701": registry.rules[0]}


@pytest.mark.parametrize(
    "mutate",
    (
        lambda payload: payload["rules"][0].pop("fees"),
        lambda payload: payload["rules"][0]["tick_size"].update(amount=0.5),
        lambda payload: payload["rules"][0].update(actual_contract="SHFE.rb2701"),
        lambda payload: payload["rules"][0]["limits"]["max_open_position"].update(unit="contract"),
    ),
)
def test_rule_release_rejects_missing_float_mismatched_or_wrong_unit(tmp_path, mutate) -> None:
    candidate = _candidate()
    instruments = build_tq_instrument_registry((candidate,))
    payload = _payload()
    mutate(payload)
    path = tmp_path / "bad-rules.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises((TypeError, ValueError)):
        load_tq_contract_rule_registry(path, instrument_registry=instruments, as_of=_AS_OF)


def test_rule_release_rejects_duplicate_contracts_and_future_provenance(tmp_path) -> None:
    candidate = _candidate()
    instruments = build_tq_instrument_registry((candidate,))
    payload = _payload()
    payload["rules"].append(json.loads(json.dumps(payload["rules"][0])))
    path = tmp_path / "duplicate.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="repeats an immutable rule identity"):
        load_tq_contract_rule_registry(path, instrument_registry=instruments, as_of=_AS_OF)

    payload["rules"][1]["version"] = 2
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="overlapping exact-contract dates"):
        load_tq_contract_rule_registry(path, instrument_registry=instruments, as_of=_AS_OF)

    future = _payload()
    future["rules"][0]["provenance"]["acquired_at"] = "2026-09-19T00:00:00Z"
    path.write_text(json.dumps(future), encoding="utf-8")
    with pytest.raises(ValueError, match="not visible"):
        load_tq_contract_rule_registry(path, instrument_registry=instruments, as_of=_AS_OF)


def test_same_exact_contract_accepts_distinct_reviewed_trading_date_rules(tmp_path) -> None:
    instruments = build_tq_instrument_registry((_candidate(),))
    payload = _payload()
    earlier = payload["rules"][0]
    earlier["effective"] = {"from": "2026-09-18", "until": "2026-09-19"}
    later = json.loads(json.dumps(earlier))
    later["version"] = 2
    later["effective"] = {"from": "2026-09-19", "until": "2026-09-20"}
    later["provenance"]["source_revision"] = "rules-v2"
    later["price_limits"]["upper"]["amount"] = "760.0"
    payload["rules"].append(later)
    path = tmp_path / "dated-rules.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    registry = load_tq_contract_rule_registry(path, instrument_registry=instruments, as_of=_AS_OF)
    assert len(registry.rules) == 2
    assert registry.rules[0].price_limits.upper_limit.amount == Decimal("750.0")
    assert registry.rules[1].price_limits.upper_limit.amount == Decimal("760.0")
    with pytest.raises(ValueError, match="one dated rule per exact contract"):
        single_rule_capture_map(registry)


def test_dynamic_release_separates_reviewed_economics_from_same_day_quote_bounds(tmp_path) -> None:
    instruments = build_tq_instrument_registry((_candidate(),))
    v1 = _payload()
    economic = v1["rules"][0]
    economic.pop("price_limits")
    payload = {
        "schema_version": "tqsdk-economic-daily-limit-release-v1",
        "release_version": 1,
        "policy": {
            "policy_id": "reviewed-tq-daily-limits",
            "version": 1,
            "effective": {"from": "2026-09-01", "until": "2027-02-01"},
            "protection_until": "2027-01-14",
            "provenance": economic["provenance"],
            "source_ref": "tqsdk:quote:v1",
        },
        "economic_rules": [economic],
    }
    path = tmp_path / "dynamic.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    release = load_tq_dynamic_rule_release(path, instrument_registry=instruments, as_of=_AS_OF)
    assert release.rule_for(release.rules[0].instrument, release.rules[0].last_trading_date, _AS_OF)
    assert not hasattr(release.rules[0], "price_limits")
    payload["policy"]["source_ref"] = "unreviewed:other-feed"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="reviewed Tq quote source"):
        load_tq_dynamic_rule_release(path, instrument_registry=instruments, as_of=_AS_OF)


def test_dynamic_policy_roll_retains_exact_history_and_rejects_same_version_drift(tmp_path) -> None:
    instruments = build_tq_instrument_registry((_candidate(),))
    economic = _payload()["rules"][0]
    economic.pop("price_limits")
    original_policy = {
        "policy_id": "reviewed-tq-daily-limits",
        "version": 1,
        "effective": {"from": "2026-09-18", "until": "2026-09-20"},
        "protection_until": "2026-09-19",
        "provenance": economic["provenance"],
        "source_ref": "tqsdk:quote:v1",
    }
    payload = {
        "schema_version": "tqsdk-economic-daily-limit-release-v1",
        "release_version": 1,
        "policy": original_policy,
        "economic_rules": [economic],
    }
    path = tmp_path / "rolling-dynamic.json"

    def load():
        path.write_text(json.dumps(payload), encoding="utf-8")
        return load_tq_dynamic_rule_release(path, instrument_registry=instruments, as_of=_AS_OF)

    first = load()
    renewed_policy = json.loads(json.dumps(original_policy))
    renewed_policy.update(
        version=2,
        effective={"from": "2026-09-20", "until": "2026-09-22"},
        protection_until="2026-09-21",
    )
    payload.update(release_version=2, policy=renewed_policy, historical_policies=[original_policy])
    renewed = load()
    source = SimpleNamespace(symbol_contracts={"DCE.i2701": "DCE.I2701"})
    TqCaptureSource._validate_symbol_rules(source, "DCE.i2701", first, renewed)
    assert renewed.historical_policies == (first.policy,)

    payload["historical_policies"] = []
    dropped = load()
    with pytest.raises(ValueError, match="dropped reviewed history"):
        TqCaptureSource._validate_symbol_rules(source, "DCE.i2701", first, dropped)

    payload["historical_policies"] = [original_policy]
    payload["release_version"] = 1
    same_version_drift = load()
    with pytest.raises(ValueError, match="rewrote reviewed history"):
        TqCaptureSource._validate_symbol_rules(source, "DCE.i2701", first, same_version_drift)


def test_dynamic_policy_can_prepublish_distinct_next_date_and_roll_without_rewriting(tmp_path) -> None:
    instruments = build_tq_instrument_registry((_candidate(),))
    economic = _payload()["rules"][0]
    economic.pop("price_limits")
    current = {
        "policy_id": "reviewed-tq-daily-limits",
        "version": 1,
        "effective": {"from": "2026-09-18", "until": "2026-09-19"},
        "protection_until": "2026-09-18",
        "provenance": economic["provenance"],
        "source_ref": "tqsdk:quote:v1",
    }
    following = json.loads(json.dumps(current))
    following.update(
        version=2,
        effective={"from": "2026-09-19", "until": "2026-09-20"},
        protection_until="2026-09-19",
    )
    payload = {
        "schema_version": "tqsdk-economic-daily-limit-release-v1",
        "release_version": 1,
        "policy": current,
        "future_policies": [following],
        "economic_rules": [economic],
    }
    path = tmp_path / "prepublished.json"

    def load():
        path.write_text(json.dumps(payload), encoding="utf-8")
        return load_tq_dynamic_rule_release(path, instrument_registry=instruments, as_of=_AS_OF)

    first = load()
    assert first.policy_for(TradingDate.parse("2026-09-18"), _AS_OF) == first.policy
    assert first.policy_for(TradingDate.parse("2026-09-19"), _AS_OF) == first.future_policies[0]
    with pytest.raises(ValueError, match="policy unavailable"):
        first.policy_for(TradingDate.parse("2026-09-20"), _AS_OF)
    source = SimpleNamespace(symbol_contracts={"DCE.i2701": "DCE.I2701"})
    payload.update(release_version=2, policy=following, historical_policies=[current], future_policies=[])
    rolled = load()
    TqCaptureSource._validate_symbol_rules(source, "DCE.i2701", first, rolled)
    payload["historical_policies"] = []
    with pytest.raises(ValueError, match="dropped reviewed history"):
        TqCaptureSource._validate_symbol_rules(source, "DCE.i2701", first, load())
    payload.update(release_version=1, policy=current, historical_policies=[], future_policies=[following])
    changed_future = json.loads(json.dumps(following))
    changed_future["version"] = 3
    payload["future_policies"] = [changed_future]
    with pytest.raises(ValueError, match="dropped reviewed history"):
        TqCaptureSource._validate_symbol_rules(source, "DCE.i2701", first, load())
    payload["future_policies"] = [following]
    following["effective"] = {"from": "2026-09-18", "until": "2026-09-20"}
    with pytest.raises(ValueError, match="overlaps"):
        load()
