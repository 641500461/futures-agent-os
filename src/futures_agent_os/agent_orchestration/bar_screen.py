"""Compact per-contract validation evidence for the deterministic review policy.

Summaries only. Never route raw source rows, daily paths or another instrument's
research to reviewers. A pass allows consideration for independent review only.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from .bar_candidate import ARMS, VERSION


def summary(instrument: str, score: dict[str, Any], through: str) -> dict[str, Any]:
    def segment(key):
        block = score[key]
        primary = block["paths"]["180"]
        return dict(
            dates=block["dates"],
            observed=block["observed"],
            closed=primary["closed"],
            net_cny=primary["net"]["1"],
            source_gaps=block["missing_ids"] + block["backwards"],
            unresolved=sum(p["unresolved"] + p["halted_dates"] for p in block["paths"].values()),
        )

    test = score["test"]["paths"]
    main = test["180"]
    return dict(
        version=VERSION,
        instrument=instrument,
        strategy=score["arm"],
        through=through,
        development=segment("development"),
        first=segment("first"),
        second=segment("second"),
        matched=main["matched"],
        matched_opposite_net_cny=main["opposite"],
        two_ticks_net_cny=main["net"]["2"],
        delay_240s_net_cny=test["240"]["net"]["1"],
        gap_trades=main["gap_trades"],
        loss_over_cap=main["breaches"],
        lower_daily_mean_cny=score["lower_mean_cny"],
        drawdown_cny=main["drawdown_cny"],
        basis="Final 1m, 5m, 15m, day and week bars. Hypothetical entry 3 minutes later, fees and one adverse tick each leg. No model or fill guarantee.",
    )


def qualifies(data: dict[str, Any], instrument: str, arm: str) -> bool:
    """Recheck the frozen minimums before admitting an installed research summary."""

    def amount(value):
        return isinstance(value, str) and Decimal(value).is_finite()

    def positive(key):
        return amount(data[key]) and Decimal(data[key]) > 0

    if (
        set(data)
        != {
            "version",
            "instrument",
            "strategy",
            "through",
            "development",
            "first",
            "second",
            "matched",
            "matched_opposite_net_cny",
            "two_ticks_net_cny",
            "delay_240s_net_cny",
            "gap_trades",
            "loss_over_cap",
            "lower_daily_mean_cny",
            "drawdown_cny",
            "basis",
        }
        or data["version"] != VERSION
        or data["instrument"] != instrument
        or arm not in ARMS
        or data["strategy"] != arm
        or not isinstance(data["basis"], str)
        or not all(type(data[k]) is int for k in ("matched", "gap_trades", "loss_over_cap"))
        or not amount(data["matched_opposite_net_cny"])
        or not amount(data["drawdown_cny"])
        or Decimal(data["drawdown_cny"]) < 0
        or date.fromisoformat(data["through"]).isoformat() != data["through"]
    ):
        return False
    for key in ("development", "first", "second"):
        s = data[key]
        if (
            set(s) != {"dates", "observed", "closed", "unresolved", "source_gaps", "net_cny"}
            or not all(type(s[k]) is int for k in ("dates", "observed", "closed", "unresolved", "source_gaps"))
            or not (12 if key == "development" else 10) <= s["closed"] <= s["observed"] <= s["dates"]
            or s["observed"] * 10 < s["dates"] * 9
            or s["unresolved"]
            or s["source_gaps"]
            or not amount(s["net_cny"])
            or Decimal(s["net_cny"]) <= 0
        ):
            return False
    first, second = data["first"], data["second"]
    total = Decimal(first["net_cny"]) + Decimal(second["net_cny"])
    other = Decimal(data["matched_opposite_net_cny"])
    return (
        data["matched"] == first["closed"] + second["closed"]
        and other.is_finite()
        and total > other
        and positive("two_ticks_net_cny")
        and positive("delay_240s_net_cny")
        and positive("lower_daily_mean_cny")
        and data["gap_trades"] == data["loss_over_cap"] == 0
    )
