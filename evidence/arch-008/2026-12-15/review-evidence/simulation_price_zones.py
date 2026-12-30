"""Isolated descriptive price intervals, not trading or calibration inputs."""

from decimal import Decimal, localcontext
from typing import Any

from futures_agent_os.agent_orchestration.simulation_window_evidence import simulation_window_evidence


def simulation_price_zones(snapshot: Any) -> dict[str, Any]:
    """Preserve ten possible current tick levels per side and shift extrema zones.

    The common uncertain anchor deliberately hides where the real current quote
    lies. Earlier same-side extrema move that entire interval, never an endpoint
    selected using the true current position. Only a fully valid 6..16 sample
    window whose terminal quote exactly matches the current quote is accepted.
    """
    unavailable: dict[str, Any] = {"status": "UNAVAILABLE", "execution_authority": False}
    try:
        validated = simulation_window_evidence(snapshot)
        if validated["window_status"] != "VALID_LATEST_WINDOW" or validated["latest_pair_status"] != "QUALIFIED_LATEST":
            return unavailable
        rows = snapshot["research_quote_window"]["records"]
        if not 6 <= len(rows) <= 16 or "statistics" not in validated:
            return unavailable
        current = snapshot["quote_records"][0]
        terminal = rows[-1]
        identity = (
            "snapshot_id",
            "snapshot_sha256",
            "observation_sha256",
            "source_ref",
            "event_time",
            "available_time",
            "as_of",
        )
        if any(not terminal.get(key) or terminal[key] != current.get(key) for key in identity):
            return unavailable
        for key in ("bid_price", "ask_price", "bid_size", "ask_size"):
            if Decimal(terminal[key]) != Decimal(current[key]):
                return unavailable
        tick = Decimal(
            snapshot["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"]
        )
        if not tick.is_finite() or tick <= 0:
            return unavailable
        tick_numerator, tick_denominator = tick.as_integer_ratio()

        def level(raw: Any) -> int:
            price = Decimal(raw)
            if not price.is_finite() or price <= 0:
                raise ValueError("invalid price")
            numerator, denominator = price.as_integer_ratio()
            whole, remainder = divmod(numerator * tick_denominator, denominator * tick_numerator)
            if remainder:
                raise ValueError("non-integral tick")
            return whole

        bids = [level(row["bid_price"]) for row in rows]
        asks = [level(row["ask_price"]) for row in rows]
        bid, ask = bids[-1], asks[-1]
        spread = ask - bid
        anchor = ((bid + ask) // 20) * 10
        # anchor <= B + spread/2 < anchor+10, B integer. Exactly ten B.
        lower = anchor - spread // 2
        upper = lower + 9
        if lower <= 0:
            return unavailable

        def zone(lo: int, hi: int) -> list[str]:
            output = []
            for value in (lo, hi):
                with localcontext() as context:
                    context.prec = max(28, len(str(abs(value))) + len(tick.as_tuple().digits) + 4)
                    output.append(format((value * tick).normalize(), "f"))
            return output

        def shifted(values: list[int], latest: int, high: bool, side_offset: int) -> list[str]:
            offset = (max(values[:-1]) if high else min(values[:-1])) - latest
            return zone(lower + side_offset + offset, upper + side_offset + offset)

        result: dict[str, Any] = dict(
            version="arch008-isolated-price-zones/1",
            status="DESCRIPTIVE_INTERVALS_ONLY",
            execution_authority=False,
            purpose="ISOLATED_DIAGNOSTIC_ONLY_NOT_TRADING_OR_CALIBRATION",
            current_bid_zone=zone(lower, upper),
            current_ask_zone=zone(lower + spread, upper + spread),
            prior_bid_low_zone=shifted(bids, bid, False, 0),
            prior_bid_high_zone=shifted(bids, bid, True, 0),
            prior_ask_low_zone=shifted(asks, ask, False, spread),
            prior_ask_high_zone=shifted(asks, ask, True, spread),
            limitations=[
                "Closed descriptive intervals, each containing ten possible tick prices, not exact extrema.",
                "These are not support or resistance, trading signals, recommended levels, or execution guarantees.",
                "Shared-anchor intervals are correlated uncertainties; do not intersect them to infer a true quote.",
                "Minute samples omit intraminute extremes. No calibration, trading, or price-level optimization use.",
            ],
        )
        # A relative earlier extreme can shift a hypothetical endpoint below zero;
        # such impossible scenarios cannot satisfy the ten-positive-level contract.
        if any(Decimal(values[0]) <= 0 for key, values in result.items() if key.endswith("_zone")):
            return unavailable
        return result
    except AttributeError, KeyError, IndexError, TypeError, ValueError, ArithmeticError:
        return unavailable
