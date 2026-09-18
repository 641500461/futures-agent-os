"""Complete TqSdk rule releases are explicit, exact, and fail closed."""

from datetime import UTC, datetime
from decimal import Decimal
import json

import pytest

from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.shared_kernel import RecordedAt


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
    with pytest.raises(ValueError, match="duplicate actual contracts"):
        load_tq_contract_rule_registry(path, instrument_registry=instruments, as_of=_AS_OF)

    future = _payload()
    future["rules"][0]["provenance"]["acquired_at"] = "2026-09-19T00:00:00Z"
    path.write_text(json.dumps(future), encoding="utf-8")
    with pytest.raises(ValueError, match="not visible"):
        load_tq_contract_rule_registry(path, instrument_registry=instruments, as_of=_AS_OF)
