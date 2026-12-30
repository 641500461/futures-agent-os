"""Versioned proposal protocol. No execution or business-state authority."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from futures_agent_os.decision import TradePlan, TradeAction
from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
from futures_agent_os.shared_kernel import canonical_sha256


@dataclass(frozen=True, slots=True)
class FullTradeIntent:
    plan: TradePlan
    entry_lower: Decimal
    entry_upper: Decimal
    target_risk: Decimal
    critic_plan_hash: str
    critic_ref: str
    portfolio_ref: str
    risk_analysis_ref: str
    thesis_predicate: ThesisInvalidationSpec
    entry_kind: str = "MARKET_WITHIN_BAND"
    protection_kind: str = "ABSOLUTE_PRICE"
    schema_version: str = "arch-full-trade-intent/1"

    def __post_init__(self) -> None:
        if not isinstance(self.plan, TradePlan) or self.plan.action is not TradeAction.OPEN:
            raise ValueError("new exposure requires an OPEN TradePlan")
        if self.schema_version != "arch-full-trade-intent/1":
            raise ValueError("unsupported full intent schema")
        for value in (self.entry_lower, self.entry_upper, self.target_risk):
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError("entry band and target risk must be positive Decimal")
        if self.entry_lower > self.entry_upper:
            raise ValueError("entry band is inverted")
        if not isinstance(self.thesis_predicate, ThesisInvalidationSpec):
            raise TypeError("thesis requires a versioned replayable predicate")
        for ref in (self.critic_ref, self.portfolio_ref, self.risk_analysis_ref):
            if not isinstance(ref, str) or not ref or any(c.isspace() for c in ref):
                raise ValueError("required independent specialist reference is absent")

    def payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "plan": self.plan.to_dict(),
            "entry_lower": str(self.entry_lower),
            "entry_upper": str(self.entry_upper),
            "entry_kind": self.entry_kind,
            "protection_kind": self.protection_kind,
            "target_risk": str(self.target_risk),
            "critic_plan_hash": self.critic_plan_hash,
            "critic_ref": self.critic_ref,
            "portfolio_ref": self.portfolio_ref,
            "risk_analysis_ref": self.risk_analysis_ref,
            "thesis_predicate": {
                "metric": self.thesis_predicate.metric,
                "operator": self.thesis_predicate.operator,
                "threshold": str(self.thesis_predicate.threshold),
                "version": self.thesis_predicate.version,
            },
        }

    @property
    def digest(self) -> str:
        return canonical_sha256(self.payload())

    @property
    def review_subject(self) -> str:
        """Every economic field is reviewed; review references cannot be circular."""
        return canonical_sha256(
            {
                key: value
                for key, value in self.payload().items()
                if key not in {"critic_ref", "portfolio_ref", "risk_analysis_ref", "critic_plan_hash"}
            }
        )

    @classmethod
    def hydrate(cls, payload: dict[str, object]) -> "FullTradeIntent":
        expected = {
            "schema_version",
            "plan",
            "entry_lower",
            "entry_upper",
            "entry_kind",
            "protection_kind",
            "target_risk",
            "critic_plan_hash",
            "critic_ref",
            "portfolio_ref",
            "risk_analysis_ref",
            "thesis_predicate",
        }
        if not isinstance(payload, dict) or set(payload) != expected:
            raise ValueError("full intent requires the exact arch-full-trade-intent/1 fields; candidate cannot execute")
        plan, predicate = payload["plan"], payload["thesis_predicate"]
        if (
            not isinstance(plan, dict)
            or not isinstance(predicate, dict)
            or set(predicate) != {"metric", "operator", "threshold", "version"}
        ):
            raise ValueError("full intent requires a typed plan and replayable thesis predicate")
        return cls(
            TradePlan.hydrate(plan),
            Decimal(str(payload["entry_lower"])),
            Decimal(str(payload["entry_upper"])),
            Decimal(str(payload["target_risk"])),
            str(payload["critic_plan_hash"]),
            str(payload["critic_ref"]),
            str(payload["portfolio_ref"]),
            str(payload["risk_analysis_ref"]),
            ThesisInvalidationSpec(
                str(predicate["metric"]),
                str(predicate["operator"]),
                Decimal(str(predicate["threshold"])),
                predicate["version"],
            ),
            str(payload["entry_kind"]),
            str(payload["protection_kind"]),
            str(payload["schema_version"]),
        )
