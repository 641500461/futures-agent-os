"""Privacy-preserving additive facts for the eight local simulation instruments.

Pure projection only: no market data, owner writes or execution permission.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from futures_agent_os.reference_market_data.proposal_reference import protection_capabilities
from .universe_authority import INSTRUMENTS

DIRECT_INSTRUMENTS = frozenset(INSTRUMENTS) - {"DCE.LH2701", "DCE.I2701"}
MISSING_CODES = frozenset(
    {
        "EXACT_OWNER_SCOPE_REQUIRED",
        "OWNER_STATE_ABSENT_OR_FUTURE",
        "POSITION_OR_ORDER_FUTURE",
        "ACCOUNT_CONSERVATION_INCONSISTENT",
        "FRESH_COMPLETE_CANONICAL_EQUITY_MARK_REQUIRED",
        "POSITION_PROTECTION_STATE_FUTURE",
        "NEGATIVE_ACCOUNT_EQUITY",
        "CURRENT_CANONICAL_RISK_AUTHORITY_REQUIRED",
        "CONTROL_OR_HEALTH_STATE_FUTURE",
    }
)


def _map(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _decimal(value: object) -> Decimal | None:
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        return None
    try:
        number = Decimal(value)
        return (
            number
            if number.is_finite() and number >= 0 and (number.is_zero() or -24 <= number.adjusted() <= 24)
            else None
        )
    except InvalidOperation, ValueError, TypeError:
        return None


def _numbers(value: Mapping[str, Any], keys: tuple[str, ...]) -> dict[str, str | None]:
    return {key: None if (number := _decimal(value.get(key))) is None else str(number) for key in keys}


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except ValueError, OverflowError:
        return None


def _owner_valid(facts: Mapping[str, Any], snapshot: Mapping[str, Any]) -> bool:
    cutoff = _time(snapshot.get("snapshot_at"))
    observed, available = _time(facts.get("as_of")), _time(facts.get("available_at"))
    return (
        isinstance(snapshot.get("account_id"), str)
        and bool(snapshot.get("account_id"))
        and snapshot.get("decision_scope") == "main-lh-i-simulation"
        and facts.get("owner") == "deterministic_domain"
        and facts.get("schema_version") == "owner-research-snapshot-v1"
        and facts.get("account_id") == snapshot.get("account_id")
        and facts.get("decision_scope") == snapshot.get("decision_scope")
        and isinstance(facts.get("source_ref"), str)
        and bool(facts.get("source_ref"))
        and cutoff is not None
        and observed is not None
        and available is not None
        and 0 <= (cutoff - observed).total_seconds() <= 30
        and available <= cutoff
    )


def _exposures(rows: object, *, pending: bool) -> list[dict[str, str]] | None:
    if not isinstance(rows, list):
        return None
    buckets: dict[tuple[str, str], Decimal] = {}
    for raw in rows:
        row = _map(raw)
        instrument, direction = row.get("instrument"), row.get("direction")
        if not isinstance(instrument, str) or instrument not in INSTRUMENTS:
            return None
        if not isinstance(direction, str) or direction not in ("LONG", "SHORT"):
            return None
        quantity = _decimal(row.get("quantity"))
        filled = _decimal(row.get("filled_quantity")) if pending else Decimal(0)
        if quantity is None or filled is None or filled > quantity:
            return None
        key = (instrument, direction)
        buckets[key] = buckets.get(key, Decimal(0)) + quantity - filled
    return [{"instrument": i, "direction": d, "quantity_lots": str(q)} for (i, d), q in sorted(buckets.items())]


def simulation_review_facts(snapshot: Mapping[str, Any], *, include_pair: bool = False) -> dict[str, Any]:
    """Validate source identity/freshness without exposing prices or labels.

    Counts and quantities are account-wide across the existing ten contracts.
    Missing/malformed/foreign state stays UNKNOWN. No current permission inferred.
    """
    instrument = snapshot.get("instrument")
    scoped = isinstance(instrument, str) and instrument in (INSTRUMENTS if include_pair else DIRECT_INSTRUMENTS)
    portfolio, risk = _map(snapshot.get("portfolio_facts")), _map(snapshot.get("risk_facts"))
    status = snapshot.get("owner_facts_status")
    portfolio_valid = scoped and status in ("PARTIAL", "AVAILABLE") and _owner_valid(portfolio, snapshot)
    risk_valid = scoped and status == "AVAILABLE" and _owner_valid(risk, snapshot)
    positions = _exposures(portfolio.get("positions"), pending=False) if portfolio_valid else None
    pending = _exposures(portfolio.get("pending_orders"), pending=True) if portfolio_valid else None
    missing = snapshot.get("owner_facts_missing")
    missing_known = isinstance(missing, list) and all(
        isinstance(code, str) and code in MISSING_CODES for code in missing
    )
    result_status = "AVAILABLE" if portfolio_valid and risk_valid else "PARTIAL" if portfolio_valid else "UNKNOWN"
    if positions is None or pending is None:
        result_status = "UNKNOWN"
    parameters = _map(
        _map(_map(_map(snapshot.get("proposal_reference_inputs")).get("governed_simulation")).get("rule_binding")).get(
            "parameters"
        )
    )
    tick, multiplier = _decimal(parameters.get("tick_size")), _decimal(parameters.get("multiplier"))
    scenarios = {}
    if scoped and tick is not None and multiplier is not None and tick > 0 and multiplier > 0:
        scenarios = {str(n): str(2 * n * tick * multiplier) for n in (1, 2, 3)}
    supplied_capability = _map(snapshot.get("proposal_reference_inputs")).get("protection_capabilities")
    capability_matches = isinstance(supplied_capability, dict) and supplied_capability == protection_capabilities()
    control = _map(risk.get("control")) if risk_valid else {}
    return {
        "schema_version": "simulation-review-facts/2",
        "execution_authority": False,
        "owner_facts_status": result_status,
        "owner_facts_missing": list(missing)
        if missing_known and isinstance(missing, list)
        else ["UNKNOWN_OR_INVALID_MISSING_CODES"],
        "units": {"amounts": "CNY", "quantity": "contract lots"},
        "account_exposure": {
            "position_count": len(portfolio["positions"]) if positions is not None else None,
            "pending_order_count": len(portfolio["pending_orders"]) if pending is not None else None,
            "positions_by_instrument_direction": positions,
            "pending_remaining_by_instrument_direction": pending,
            "scope": "Entire existing ten-contract owner account; no prices or margin-derived valuations",
        },
        "risk_capacity_cny": _numbers(
            risk if risk_valid else {},
            ("available_risk", "reserved_risk", "position_stop_risk_at_basis", "pending_open_approved_risk_cap"),
        ),
        "risk_limits": _numbers(
            _map(risk.get("limits")) if risk_valid else {},
            ("max_single_loss", "max_quantity", "max_daily_drawdown", "authority_ceiling", "single_request_cap"),
        ),
        "owner_control_observation": {
            k: v for k, v in control.items() if k in ("paused", "stop_fence_present") and type(v) is bool
        },
        "risk_semantics": "Capacity only, not trade approval. Available=min(unexpired HELD headroom,single cap). Basis stop risk excludes fees/gaps/slippage; not guaranteed maximum loss.",
        "entry_execution": {
            "kind": "MARKET_WITHIN_BAND",
            "checks": "Submission checks current long ask/short bid. Later eligible book still checks band, expiry, directional stop risk, approved cap and cash; not a future signal watcher.",
            "conditional_proposal": "Unobserved future pullback/rebound/depth/spread prerequisites unsupported by owner are NOT_EXECUTABLE_AS_PROPOSED; do not erase or presume observed. No direction selected.",
        },
        "protection": {
            "snapshot_capability_matches_source": capability_matches,
            "current_execution_readiness": "NOT_EVALUATED",
            "guaranteed_fill": False,
            "mechanism": "Eligible quote consumption checks long bid/short ask stop, optional target/deadline and owner reduction. Deadline is quote-driven; rules/offset/liquidity can leave residual exposure.",
            "current_target_deadline": "UNKNOWN: origin order fields absent from owner lot projection",
            "slippage_model": "L1 default extra slippage zero is simulator configuration, not empirical calibration; gaps may worsen stop fill.",
        },
        "slippage": {"status": "UNKNOWN", "cny": None},
        "cost_scenarios": {
            "calibration": "UNVERIFIED_ILLUSTRATIVE",
            "assumption": "Additional adverse ticks PER LEG beyond quoted spread; one lot, two legs",
            "formula": "2*ticks_per_leg*tick_size*multiplier",
            "additional_round_trip_cny_per_lot": scenarios,
            "accounting": "Executable entry/exit PnL already includes spread; subtract fees and additional slippage only. Scenarios are neither expected return nor guaranteed loss ceilings.",
        },
    }
