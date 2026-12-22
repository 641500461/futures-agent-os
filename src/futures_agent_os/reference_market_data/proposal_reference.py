"""Persisted, reusable proposal estimates. Never an execution-rule resolver.

Source publication may be unknown and source parameters may be old. Neither
condition expires this reference. The owner independently resolves current rules
and quote/account/risk/authorization facts before any simulation order.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import re
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.engine import Connection

from futures_agent_os.shared_kernel import canonical_sha256

SCHEMA = "arch008-contract-reference/1"
PARAMETERS = ("tick_size", "multiplier", "margin_long_rate", "margin_short_rate")
OFFSETS = ("open", "close_today", "close_yesterday")


def _time(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("REFERENCE_AWARE_TIMESTAMP_REQUIRED")
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("REFERENCE_AWARE_TIMESTAMP_REQUIRED")
    return result


def _number(value: object, *, zero: bool = False, rate: bool = False) -> Decimal:
    # Text-only avoids irreversible binary-float conversion and bool-as-number.
    if not isinstance(value, str):
        raise ValueError("REFERENCE_DECIMAL_TEXT_REQUIRED")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("REFERENCE_INVALID_DECIMAL") from exc
    if not result.is_finite() or result < 0 or (not zero and result == 0) or (rate and result > 1):
        raise ValueError("REFERENCE_INVALID_DECIMAL")
    return result


def _exact_scope(instrument: object, decision_scope: object) -> None:
    from futures_agent_os.adapters.tqsdk_quotes import _identity

    if not isinstance(instrument, str) or instrument != instrument.upper():
        raise ValueError("REFERENCE_EXACT_SCOPE_REQUIRED")
    try:
        _, _, main = _identity(instrument)
    except ValueError:
        raise ValueError("REFERENCE_EXACT_SCOPE_REQUIRED") from None
    if (
        main
        or not isinstance(decision_scope, str)
        or not decision_scope.strip()
        or decision_scope != decision_scope.strip()
    ):
        raise ValueError("REFERENCE_EXACT_SCOPE_REQUIRED")


def validate_reference(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one exact-contract source; nullable parameters remain missing."""
    required = {
        "schema_version",
        "instrument",
        "decision_scope",
        "source_url",
        "source_ref",
        "acquired_at",
        "published_at",
        "source_updated_text",
        "source_content_sha256",
        "parameters",
    }
    if set(payload) != required or payload.get("schema_version") != SCHEMA:
        raise ValueError("REFERENCE_SCHEMA_MISMATCH")
    _exact_scope(payload["instrument"], payload["decision_scope"])
    for name in ("source_url", "source_ref"):
        if not isinstance(payload[name], str) or not payload[name].strip():
            raise ValueError("REFERENCE_SOURCE_REQUIRED")
    if not payload["source_url"].startswith("https://"):
        raise ValueError("REFERENCE_SOURCE_URL_REQUIRED")
    if not isinstance(payload["source_content_sha256"], str) or not re.fullmatch(
        r"[0-9a-f]{64}", payload["source_content_sha256"]
    ):
        raise ValueError("REFERENCE_SOURCE_HASH_REQUIRED")
    acquired = _time(payload["acquired_at"])
    if payload["published_at"] is not None and _time(payload["published_at"]) > acquired:
        raise ValueError("REFERENCE_PUBLICATION_AFTER_ACQUISITION")
    if payload["source_updated_text"] is not None and not isinstance(payload["source_updated_text"], str):
        raise ValueError("REFERENCE_SOURCE_UPDATED_TEXT_REQUIRED")
    params = payload["parameters"]
    if not isinstance(params, Mapping) or set(params) != {*PARAMETERS, "fees"}:
        raise ValueError("REFERENCE_PARAMETER_SHAPE")
    for name in PARAMETERS:
        if params[name] is not None:
            _number(params[name], rate=name.startswith("margin_"))
    fees = params["fees"]
    if not isinstance(fees, Mapping) or set(fees) != set(OFFSETS):
        raise ValueError("REFERENCE_FEE_SHAPE")
    for fee in fees.values():
        if fee is None:
            continue
        if not isinstance(fee, Mapping) or set(fee) != {"basis", "value"}:
            raise ValueError("REFERENCE_FEE_SHAPE")
        if fee["basis"] not in {"NOTIONAL_RATE", "CNY_PER_LOT"}:
            raise ValueError("REFERENCE_FEE_BASIS")
        _number(fee["value"], zero=True, rate=fee["basis"] == "NOTIONAL_RATE")
    return deepcopy(dict(payload))


def publish_reference(connection: Connection, payload: Mapping[str, Any]) -> str:
    """Caller controls commit; retries reuse the original DB recording time."""
    value = validate_reference(payload)
    ref = canonical_sha256(value)
    connection.execute(
        text("""INSERT INTO fao.contract_reference_parameter
            (reference_sha256,instrument,decision_scope,acquired_at,published_at,
             source_url,source_ref,source_updated_text,payload)
            VALUES (:ref,:instrument,:decision_scope,:acquired,:published,
             :source_url,:source_ref,:source_updated_text,CAST(:payload AS jsonb))
            ON CONFLICT (reference_sha256) DO NOTHING"""),
        {
            "ref": ref,
            **value,
            "acquired": _time(value["acquired_at"]),
            "published": None if value["published_at"] is None else _time(value["published_at"]),
            "payload": json.dumps(value, allow_nan=False),
        },
    )
    return ref


def read_reference(connection: Connection, *, instrument: str, decision_scope: str, as_of: datetime) -> dict[str, Any]:
    _exact_scope(instrument, decision_scope)
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("REFERENCE_AWARE_TIMESTAMP_REQUIRED")
    row = (
        connection.execute(
            text("""SELECT reference_sha256,payload,recorded_at FROM fao.contract_reference_parameter
            WHERE instrument=:instrument AND decision_scope=:scope AND acquired_at<=:cutoff
              AND recorded_at<=:cutoff AND (published_at IS NULL OR published_at<=:cutoff)
            ORDER BY acquired_at DESC,recorded_at DESC,reference_sha256 DESC LIMIT 1"""),
            {"instrument": instrument, "scope": decision_scope, "cutoff": as_of},
        )
        .mappings()
        .first()
    )
    if row is None:
        return {
            "status": "MISSING",
            "instrument": instrument,
            "decision_scope": decision_scope,
            "missing": ["persisted_contract_reference"],
            "execution_authority": False,
        }
    value = validate_reference(row["payload"])
    if value["instrument"] != instrument or value["decision_scope"] != decision_scope:
        raise ValueError("REFERENCE_STORED_SCOPE_MISMATCH")
    return {
        "status": "AVAILABLE_REFERENCE",
        "reference_sha256": row["reference_sha256"],
        "recorded_at": row["recorded_at"].isoformat(),
        **value,
        "age_seconds_since_acquisition": str(Decimal(str((as_of - _time(value["acquired_at"])).total_seconds()))),
        "reuse_policy": "RETAIN_AND_REUSE_WITHOUT_TTL; source age is informational",
        "execution_authority": False,
    }


def protection_capabilities() -> dict[str, Any]:
    """Describe the existing full-intent owner protocol, without choosing a stop."""
    return {
        "source_ref": "arch-full-trade-intent/1;BoundPlanRuntime.submit",
        "entry_kind": "MARKET_WITHIN_BAND",
        "protection_kind": "ABSOLUTE_PRICE",
        "required": ["directional stop_price", "positive max_loss", "target_risk", "entry_lower", "entry_upper"],
        "optional": ["take_profit_price", "time_limit_at"],
        "thesis_predicate_metrics": ["bid", "ask", "mid", "elapsed_seconds"],
        "thesis_predicate_operators": ["LT", "LTE", "GT", "GTE", "EQ"],
        "constraints": [
            "All prices must be tick aligned and inside current owner price limits",
            "Long stop below current entry; short stop above current entry",
            "Take profit, if supplied, must be on the profitable side; deadline must be in the future",
            "Structural stop and thesis require strategy evidence; references do not supply a thesis",
            "Critic, Portfolio and Risk Analyst reviews follow a candidate before full intent submission",
        ],
        "risk_formula": "abs(entry_price-stop_price)*multiplier*quantity excludes fees and uncertain slippage",
        "risk_caveats": [
            "Stops are triggers, not guaranteed fill prices; gaps, limits and liquidity can increase loss",
            "Reference margin is not a loss budget or available account cash",
            "Unknown slippage is not zero; target/stop distance must allow explicit cost scenarios",
            "Owner rechecks current rules, quotes, account, risk and authority JIT; reference is advisory",
        ],
        "execution_authority": False,
    }


def _vendor_reference_inputs(
    reference: Mapping[str, Any], quote_records: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Compute one-lot scenarios from final snapshot quotes using Decimal only.

    Each flat-price round trip crosses the book once in total: long opens ask
    and closes bid, short opens bid and closes ask. Fee amounts use each leg's
    quote. No extra half/full spread or assumed slippage is added.
    """
    result: dict[str, Any] = {
        "reference": deepcopy(dict(reference)),
        "protection_capabilities": protection_capabilities(),
        "execution_authority": False,
        "slippage": {"status": "UNKNOWN", "cny": None},
        "calculation_status": "MISSING_REFERENCE",
        "missing": [],
        "calculation_semantics": "One-lot flat-price crossing scenario, not a forecast or execution authorization; unrounded CNY",
    }
    if reference.get("status") != "AVAILABLE_REFERENCE":
        result["missing"] = ["persisted_contract_reference"]
        return result
    value = validate_reference(
        {
            k: reference[k]
            for k in (
                "schema_version",
                "instrument",
                "decision_scope",
                "source_url",
                "source_ref",
                "acquired_at",
                "published_at",
                "source_updated_text",
                "source_content_sha256",
                "parameters",
            )
        }
    )
    return _cost_estimates(value["parameters"], quote_records, value["instrument"], result)


def _cost_estimates(params, quote_records, instrument, result):
    missing = [name for name in PARAMETERS if params[name] is None]
    missing.extend("fees." + offset for offset in OFFSETS if params["fees"][offset] is None)
    result["missing"] = missing
    if not quote_records:
        result["calculation_status"] = "MISSING_QUOTE"
        result["missing"] = [*missing, "current_snapshot_bid_ask"]
        return result
    # RAM ingress is permitted to replace SQL marks; final merged records are
    # passed by SourceQuoteReader. Source timestamps and identity remain visible.
    quote = max(quote_records, key=lambda row: _time(row["as_of"]))
    if quote.get("instrument", instrument) != instrument:
        raise ValueError("REFERENCE_QUOTE_CONTRACT_MISMATCH")
    bid, ask = _number(quote["bid_price"]), _number(quote["ask_price"])
    if bid > ask:
        raise ValueError("REFERENCE_CROSSED_QUOTE")
    result["quote_basis"] = deepcopy(dict(quote))
    multiplier = None if params["multiplier"] is None else _number(params["multiplier"])
    tick = None if params["tick_size"] is None else _number(params["tick_size"])
    if multiplier is None:
        result["calculation_status"] = "PARTIAL_REFERENCE"
        return result
    result["tick_value_cny_per_lot"] = None if tick is None else str(tick * multiplier)
    spread = (ask - bid) * multiplier
    result["spread_cny_per_lot"] = str(spread)
    scenarios = {}

    def fee(offset: str, price: Decimal) -> Decimal | None:
        schedule = params["fees"][offset]
        if schedule is None:
            return None
        amount = _number(schedule["value"], zero=True, rate=schedule["basis"] == "NOTIONAL_RATE")
        return amount if schedule["basis"] == "CNY_PER_LOT" else price * multiplier * amount

    for direction, entry, exit_price, margin_name in (
        ("LONG", ask, bid, "margin_long_rate"),
        ("SHORT", bid, ask, "margin_short_rate"),
    ):
        opening_fee = fee("open", entry)
        exits = {}
        for offset in ("close_today", "close_yesterday"):
            closing_fee = fee(offset, exit_price)
            total_fee = None if opening_fee is None or closing_fee is None else opening_fee + closing_fee
            known_cost = None if total_fee is None else total_fee + spread
            exits[offset] = {
                "exit_price": str(exit_price),
                "close_fee_cny": None if closing_fee is None else str(closing_fee),
                "round_trip_fees_cny": None if total_fee is None else str(total_fee),
                "spread_plus_fees_cny_excluding_slippage": None if known_cost is None else str(known_cost),
                "break_even_price_move_excluding_slippage": None
                if known_cost is None
                else str(known_cost / multiplier),
            }
        rate = params[margin_name]
        scenarios[direction] = {
            "quantity_lots": "1",
            "entry_price": str(entry),
            "notional_cny": str(entry * multiplier),
            "reference_margin_cny": None if rate is None else str(entry * multiplier * _number(rate, rate=True)),
            "open_fee_cny": None if opening_fee is None else str(opening_fee),
            "exit_scenarios": exits,
        }
    result["one_lot_scenarios"] = scenarios
    result["calculation_status"] = "PARTIAL_REFERENCE" if missing else "AVAILABLE_REFERENCE_ESTIMATE"
    result["slippage_sensitivity"] = {
        "assumption": "Illustrative additional adverse ticks PER LEG, beyond quoted bid/ask spread; not calibrated",
        "formula": "2*ticks_per_leg*tick_size*multiplier*quantity",
        "additional_round_trip_cny_per_lot": {}
        if tick is None
        else {str(n): str(2 * n * tick * multiplier) for n in (1, 2, 3)},
    }
    return result


def simulation_rule_inputs(snapshot) -> dict[str, Any]:
    """Project exact rules already bound to the current RAM quote snapshot."""
    from futures_agent_os.reference_market_data.contract_rules import FeeBasis, _rule_payload

    rule = snapshot.rule_resolution.rule

    def fee(value):
        if value.basis is FeeBasis.PER_LOT:
            return {"basis": "CNY_PER_LOT", "value": str(value.per_lot.amount)}
        return {"basis": "NOTIONAL_RATE", "value": str(value.notional_rate.value)}

    return {
        "status": "SNAPSHOT_BOUND_SIMULATION_RULE",
        "instrument": rule.instrument.reference_id,
        "snapshot_id": str(snapshot.snapshot_id),
        "snapshot_sha256": snapshot.expected_content_sha256,
        "as_of": snapshot.as_of.value.isoformat(),
        "rule_id": str(rule.rule_id),
        "rule_version": rule.version,
        "rule": {
            key: value
            for key, value in _rule_payload(rule).items()
            if key
            in {
                "provenance",
                "effective",
                "minimum_order_quantity",
                "price_limits",
                "last_trading_date",
                "offset_rules",
            }
        },
        "rule_sha256": canonical_sha256(cast(Any, _rule_payload(rule))),
        "parameters": {
            "tick_size": str(rule.tick_size.amount),
            "multiplier": str(rule.multiplier.amount),
            "margin_long_rate": str(rule.margin.initial_ratio.value),
            "margin_short_rate": str(rule.margin.initial_ratio.value),
            "fees": {
                "open": fee(rule.fees.open_fee),
                "close_today": fee(rule.fees.close_today_fee),
                "close_yesterday": fee(rule.fees.close_fee),
            },
        },
        "authority": "GOVERNED_SIMULATOR_RULE_AT_SNAPSHOT; not a new order permission or latest exchange claim",
        "execution_authority": False,
    }


def proposal_reference_inputs(
    reference: Mapping[str, Any],
    quote_records: Sequence[Mapping[str, Any]],
    simulation_rule: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    vendor = _vendor_reference_inputs(reference, quote_records)
    for repeated in ("reference", "protection_capabilities", "slippage", "execution_authority"):
        vendor.pop(repeated, None)
    vendor["reference_path"] = "proposal_reference_inputs.reference"
    vendor["cost_basis"] = "THIRD_PARTY_REFERENCE_BASELINE_ONLY; may differ from governed simulator charges"
    governed = {"calculation_status": "MISSING_SNAPSHOT_BOUND_SIMULATION_RULE", "execution_authority": False}
    if simulation_rule is not None:
        if simulation_rule.get("instrument") != reference.get("instrument"):
            raise ValueError("REFERENCE_SIMULATION_CONTRACT_MISMATCH")
        if quote_records and any(
            q.get("snapshot_sha256") != simulation_rule.get("snapshot_sha256") for q in quote_records
        ):
            raise ValueError("REFERENCE_SIMULATION_QUOTE_BINDING_MISMATCH")
        base = {
            "calculation_status": "MISSING_QUOTE",
            "missing": [],
            "execution_authority": False,
            "cost_basis": "GOVERNED_SIMULATION_RULE_AT_SNAPSHOT",
            "rule_binding": deepcopy(dict(simulation_rule)),
        }
        governed = _cost_estimates(simulation_rule["parameters"], quote_records, simulation_rule["instrument"], base)
    return {
        "reference": deepcopy(dict(reference)),
        "vendor_baseline": vendor,
        "governed_simulation": governed,
        "protection_capabilities": protection_capabilities(),
        "primary_cost_basis": "governed_simulation; vendor_baseline is a separate reference, never a replacement for simulator charges",
        "slippage": {"status": "UNKNOWN", "cny": None},
        "execution_authority": False,
        "pnl_accounting": "For gross PnL already using executable entry/exit prices subtract fees and additional slippage only; spread is already in those prices. Spread-plus-fees is only the separate flat-price crossing hurdle.",
        "scenario_scope": "One-lot CNY conversions, not stop/target recommendations, expected return, or guaranteed maximum loss",
    }
