"""Concrete external adapters behind domain-owned ports."""

from .codex_app_server import (
    CodexAppServerProvider as CodexGenericModelProvider,
    CodexTurnTransport,
    OfficialCodexAppServerTransport,
)
from .iwencai_openapi import (
    IwencaiEvidence,
    IwencaiHttpResult,
    IwencaiOpenApiClient,
    IwencaiRequest,
    IwencaiSkill,
    IwencaiTransport,
    UrlLibIwencaiTransport,
)
from .official_exchange_daily import (
    HttpReadResult,
    OfficialDailyRawFile,
    OfficialDailySource,
    OfficialExchangeDailyClient,
    ReadOnlyHttpTransport,
    UrlLibReadOnlyTransport,
    official_daily_url,
)
from .official_research_series import (
    OFFICIAL_RESEARCH_ROLL_POLICY,
    OFFICIAL_RESEARCH_SERIES_NORMALIZER,
    OfficialResearchSeriesBundle,
    materialize_official_research_series,
)
from .official_daily_bars import OfficialDailyBar, normalize_official_daily
from .official_daily_dataset import (
    OFFICIAL_DAILY_DATASET_SCHEMA,
    OFFICIAL_DAILY_NORMALIZER,
    OfficialDailyDatasetBundle,
    materialize_official_daily_datasets,
)
from .tqsdk_quote_quality import (
    LOCAL_SIMULATION_Q4_POLICY_V1,
    TqCertifiedQuoteWindow,
    TqQuoteWindowQualityPolicy,
    assemble_tq_market_snapshot,
    certify_tq_quote_window,
)
from .tqsdk_strategy_agent import TqQuoteStrategyAgent, TqQuoteStrategyPolicy, snapshot_artifact_ref
from .tqsdk_owner_gate import OwnerPlanPolicy, OwnerPlanResult, owner_materialize_trade_plan
from .tqsdk_simulation import (
    OwnerSimulationResult,
    SimulationReviewResult,
    TqSimulationCycleResult,
    review_simulation_episode,
    run_tq_simulation_cycle,
    simulate_owner_plan,
)
from .tqsdk_readiness import (
    REQUIRED_VARIETIES,
    TqThreeVarietyReadiness,
    TqVarietyReadiness,
    assess_tq_variety_readiness,
    apply_tq_reference_release,
    apply_tq_reference_releases,
    build_tq_three_variety_readiness,
    load_tq_source_use_grants,
)
from .tqsdk_reference_gate import TqReferenceReleaseCheck, check_tq_reference_release
from .tqsdk_rule_release import TQ_RULE_RELEASE_SCHEMA, load_tq_contract_rule_registry
from .tqsdk_calendar_release import TQ_CALENDAR_RELEASE_SCHEMA, load_tq_trading_calendar
from .tqsdk_quote_capture import CapturedTqQuoteWindow, TqQuoteCaptureResult, capture_tq_quote_windows
from .openai_responses import OpenAIResponsesProvider, ResponseTransport
from .research_model_payload import (
    R002_EXPERIMENT_DESIGN_SCHEMA,
    R002_INDEPENDENT_CRITIC_SCHEMA,
    R002_RESEARCH_SYNTHESIS_SCHEMA,
)

__all__ = [
    "CodexGenericModelProvider",
    "CodexTurnTransport",
    "OfficialCodexAppServerTransport",
    "HttpReadResult",
    "OfficialDailyRawFile",
    "OfficialDailySource",
    "OfficialExchangeDailyClient",
    "OFFICIAL_RESEARCH_ROLL_POLICY",
    "OFFICIAL_RESEARCH_SERIES_NORMALIZER",
    "OfficialResearchSeriesBundle",
    "materialize_official_research_series",
    "ReadOnlyHttpTransport",
    "UrlLibReadOnlyTransport",
    "official_daily_url",
    "OfficialDailyBar",
    "normalize_official_daily",
    "OFFICIAL_DAILY_DATASET_SCHEMA",
    "OFFICIAL_DAILY_NORMALIZER",
    "OfficialDailyDatasetBundle",
    "materialize_official_daily_datasets",
    "LOCAL_SIMULATION_Q4_POLICY_V1",
    "TqCertifiedQuoteWindow",
    "TqQuoteWindowQualityPolicy",
    "assemble_tq_market_snapshot",
    "certify_tq_quote_window",
    "TqQuoteStrategyAgent",
    "TqQuoteStrategyPolicy",
    "snapshot_artifact_ref",
    "OwnerPlanPolicy",
    "OwnerPlanResult",
    "owner_materialize_trade_plan",
    "OwnerSimulationResult",
    "SimulationReviewResult",
    "TqSimulationCycleResult",
    "review_simulation_episode",
    "run_tq_simulation_cycle",
    "simulate_owner_plan",
    "REQUIRED_VARIETIES",
    "TqThreeVarietyReadiness",
    "TqVarietyReadiness",
    "assess_tq_variety_readiness",
    "apply_tq_reference_release",
    "apply_tq_reference_releases",
    "build_tq_three_variety_readiness",
    "load_tq_source_use_grants",
    "TqReferenceReleaseCheck",
    "check_tq_reference_release",
    "TQ_RULE_RELEASE_SCHEMA",
    "load_tq_contract_rule_registry",
    "TQ_CALENDAR_RELEASE_SCHEMA",
    "load_tq_trading_calendar",
    "CapturedTqQuoteWindow",
    "TqQuoteCaptureResult",
    "capture_tq_quote_windows",
    "IwencaiEvidence",
    "IwencaiHttpResult",
    "IwencaiOpenApiClient",
    "IwencaiRequest",
    "IwencaiSkill",
    "IwencaiTransport",
    "UrlLibIwencaiTransport",
    "OpenAIResponsesProvider",
    "ResponseTransport",
    "R002_EXPERIMENT_DESIGN_SCHEMA",
    "R002_INDEPENDENT_CRITIC_SCHEMA",
    "R002_RESEARCH_SYNTHESIS_SCHEMA",
]
