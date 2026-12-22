"""Public, passive native research task contract; no SQL, grants or trading."""

from __future__ import annotations
from copy import deepcopy
from dataclasses import dataclass
from collections.abc import Mapping
import json
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from typing import Any, cast
from futures_agent_os.learning_review.arch_learning import normalized
from futures_agent_os.agent_orchestration.arch_model_budget import (
    TOTAL_TOKEN_CAP,
    CURRENT_TOTAL_TOKEN_CAP,
    NATIVE_OUTPUT_TOKEN_CAP,
    model_budget_policy,
    token_budget_warnings,
)
from futures_agent_os.research_experiment.mvp_r_003.model_workloads import (
    HYPOTHESIS_SCHEMA,
    MvpR003ModelWorkloads,
    ModelWorkloadObservationError,
    StructuredModelConfig as LegacyStructuredModelConfig,
)

CRITERION_POLICY = "mvp-r003-relative-comparisons/v1"
NATIVE_CONTRACT = "arch008-native-supported-proposals/2"


CURRENT_NATIVE_OUTPUT_TOKEN_CAP = CURRENT_TOTAL_TOKEN_CAP


@dataclass(frozen=True, slots=True)
class StructuredModelConfig(LegacyStructuredModelConfig):
    """Current native defaults; explicit archived configurations remain valid."""

    max_output_tokens: int = CURRENT_NATIVE_OUTPUT_TOKEN_CAP


def native_model_budget_policy() -> dict[str, object]:
    return {
        **model_budget_policy("native_hypothesis", CURRENT_TOTAL_TOKEN_CAP),
        "version": "arch008-native-token-budget/1",
        "max_total_tokens": CURRENT_TOTAL_TOKEN_CAP,
        "native_max_output_tokens": CURRENT_NATIVE_OUTPUT_TOKEN_CAP,
    }


class SupportedNativeWorkloads(MvpR003ModelWorkloads):
    """Declare the compiler's actual language before requesting new ideas.

    This changes only the standalone task; generic MVP and Main contracts retain
    their original schemas. Declining is a successful research outcome.
    """

    def _request_extensions(self) -> Mapping[str, object]:
        from futures_agent_os.adapters.provider_environment import empty_tool_environment_binding

        return {
            "expected_provider_environment": empty_tool_environment_binding(),
            "model_budget_policy": getattr(self, "_native_budget_policy", model_budget_policy()),
        }

    def generate_hypotheses(
        self,
        episode,
        config,
        *,
        validation_config=None,
        criterion_policy=CRITERION_POLICY,
        advisory_horizon=None,
        observation_evidence=None,
    ):
        if (
            type(config.max_output_tokens) is not int
            or not 1 <= config.max_output_tokens <= CURRENT_NATIVE_OUTPUT_TOKEN_CAP
        ):
            raise ValueError("NATIVE_RESEARCH_OUTPUT_BUDGET_INVALID")
        # Retain the exact legacy request policy for explicitly frozen old
        # output configurations. Current callsites and defaults use the new cap.
        self._native_budget_policy = (
            model_budget_policy()
            if config.max_output_tokens <= NATIVE_OUTPUT_TOKEN_CAP
            else native_model_budget_policy()
        )
        if validation_config is None:
            raise ValueError("EXPLICIT_NATIVE_VALIDATION_CONFIG_REQUIRED")
        schema: dict[str, Any] = cast(dict[str, Any], deepcopy(HYPOTHESIS_SCHEMA))
        schema["required"] = ["status", "reason", "hypotheses"]
        schema["properties"].update(
            status={"type": "string", "enum": ["PROPOSED", "DECLINE_NO_SUPPORTED_HYPOTHESIS"]},
            reason={"type": "string", "minLength": 1, "maxLength": 2000},
        )
        schema["properties"]["hypotheses"]["minItems"] = 0
        properties = schema["properties"]["hypotheses"]["items"]["properties"]
        constraints = {
            "family": ["MOMENTUM_CONTINUATION"],
            "direction": ["FOLLOW"],
            "threshold": [format(validation_config.signal_threshold, "f")],
            "market_condition": [episode.market_state],
            "primary_metric": ["signal_accuracy"],
            "control": ["inverted signal direction"],
            "cost_assumption_ref": [episode.cost_ref.uri],
        }
        for field, values in constraints.items():
            properties[field]["enum"] = values
        for field in ("supporting_evidence_refs", "strongest_counter_evidence_refs"):
            properties[field]["items"]["enum"] = sorted(episode.available_ref_uris)
        policy = {
            "contract": NATIVE_CONTRACT,
            "criterion_policy": CRITERION_POLICY,
            "horizon": "daily-close",
            "supported_constraints": constraints,
            "fixed_comparisons": [
                "FOLLOW signal_accuracy > inverted-control signal_accuracy",
                "FOLLOW stressed_net_return > inverted-control stressed_net_return",
                "FOLLOW positive_fold_ratio >= 0.5",
            ],
            "verdict_scope": "REGISTERED_RELATIVE_COMPARISONS_NOT_FREE_TEXT_HYPOTHESIS_TRUTH",
            "research_only": True,
            "current_edge_or_strategy_qualification": False,
        }
        contract_name = NATIVE_CONTRACT
        if criterion_policy != CRITERION_POLICY:
            from futures_agent_os.research_experiment.current_ag_daily import (
                CURRENT_POLICY,
                CURRENT_SCOPE,
                CURRENT_CRITERIA,
                current_code_ref,
            )

            if criterion_policy != CURRENT_POLICY:
                raise ValueError("UNSUPPORTED_NATIVE_COMPILER_POLICY")
            if not advisory_horizon:
                raise ValueError("CURRENT_ADVISORY_HORIZON_REQUIRED_BEFORE_GENERATION")
            from futures_agent_os.research_experiment.current_ag_daily import CURRENT_OBSERVATION_CONTRACT

            if not observation_evidence or observation_evidence.get("contract") != CURRENT_OBSERVATION_CONTRACT:
                raise ValueError("CURRENT_FACTUAL_OBSERVATIONS_REQUIRED_BEFORE_GENERATION")
            contract_name = "arch008-native-current-ag-daily/3"
            constraints["direction"] = ["FOLLOW", "INVERT"]
            constraints["family"] = ["MOMENTUM_CONTINUATION", "MEAN_REVERSION"]
            properties["direction"]["enum"] = constraints["direction"]
            properties["family"]["enum"] = constraints["family"]
            policy.update(
                contract=contract_name,
                criterion_policy=CURRENT_POLICY,
                verdict_scope=CURRENT_SCOPE,
                criterion_parameters=dict(CURRENT_CRITERIA),
                stop_rule={
                    "consecutive_failed_folds": validation_config.stop_after_failures,
                    "minimum_fold_signal_accuracy": str(validation_config.minimum_signal_accuracy),
                },
                fixed_comparisons=[
                    "Retained OOS signal-count-weighted accuracy > same-fold inverted control",
                    "Retained OOS double-cost stressed net return > same-fold same-signal-count control",
                    "Positive retained populated-fold ratio >= 0.5",
                ],
                model_holdout_or_forward_evidence=False,
                advisory_horizon=advisory_horizon,
                policy_source_ref=current_code_ref(),
                family_direction_mapping={"FOLLOW": "MOMENTUM_CONTINUATION", "INVERT": "MEAN_REVERSION"},
            )
        value, receipt = self._invoke(
            contract_name,
            "Propose zero to three independently motivated, falsifiable historical research ideas ONLY within the "
            "supplied compiler policy. The enum constraints describe implementation support, not a desired result. "
            "Do not claim PASS, profitability, current edge or strategy qualification. You may DECLINE with empty "
            "hypotheses if no defensible supported idea exists; never invent an idea to satisfy a count. A policy "
            "verdict evaluates only the three fixed comparisons, not arbitrary free-text scientific truth. "
            "PROPOSED requires one to three distinct hypotheses. DECLINE requires zero hypotheses. "
            "Use only supplied direction/family enums; do not substitute intraday horizons, unregistered metrics, conditions or references.",
            {
                "episode": episode.to_dict(),
                "compiler_policy": policy,
                **({"observation_evidence": observation_evidence} if observation_evidence is not None else {}),
            },
            schema,
            config,
        )
        self.last_generation_contract = contract_name
        value = cast(dict[str, Any], value)
        Draft202012Validator(schema).validate(value)
        self.last_generation_status = value["status"]
        self.last_generation_reason = value["reason"]
        if value["status"] == "DECLINE_NO_SUPPORTED_HYPOTHESIS":
            if value["hypotheses"]:
                raise ValueError("DECLINE_MUST_NOT_CONTAIN_HYPOTHESES")
            return (), receipt
        if not value["hypotheses"]:
            raise ValueError("PROPOSED_REQUIRES_SUPPORTED_HYPOTHESIS")
        if criterion_policy != CRITERION_POLICY:
            for item in value["hypotheses"]:
                expected_family = {"FOLLOW": "MOMENTUM_CONTINUATION", "INVERT": "MEAN_REVERSION"}[item["direction"]]
                if item["family"] != expected_family:
                    raise ValueError("CURRENT_NATIVE_FAMILY_DIRECTION_MISMATCH")
        hypotheses = tuple(self._hypothesis(episode, item, index) for index, item in enumerate(value["hypotheses"], 1))
        semantics = value["hypotheses"]
        if len({json.dumps(item, sort_keys=True) for item in semantics}) != len(semantics):
            raise ValueError("DUPLICATE_NATIVE_HYPOTHESIS")
        return hypotheses, receipt


class RecordingBoundedTransport:
    """Observe budget locally; the official provider hard cap is not exposed."""

    def __init__(self, transport, record):
        self.transport, self.record = transport, record

    def __call__(self, request):
        self.record["model_request"] = normalized(request)
        response = self.transport(request)
        self.record["model_observation"] = normalized(response)
        self.record["output_budget_enforcement"] = "OBSERVED_RESPONSE_REJECTION_ONLY"
        self.record["provider_hard_output_cap"] = "NOT_EXPOSED"
        # A failed provider turn may legitimately have no usage. Preserve it
        # for the workload's typed observation diagnosis before budget parsing.
        if response.get("status") not in (None, "completed"):
            self.record["budget_observation_status"] = "UNAVAILABLE_PROVIDER_NOT_COMPLETED"
            return response
        usage = response.get("usage")
        if not isinstance(usage, Mapping):
            raise ModelWorkloadObservationError(
                ("NATIVE_RESEARCH_OBSERVED_USAGE_REQUIRED",),
                {"usage_present": False, "provider_status_completed": response.get("status") == "completed"},
            )
        input_tokens = usage.get("inputTokens")
        output = usage.get("outputTokens")
        total = usage.get("totalTokens")
        if (
            type(input_tokens) is not int
            or type(output) is not int
            or type(total) is not int
            or min(input_tokens, output, total) < 0
            or input_tokens + output != total
        ):
            raise ValueError("NATIVE_RESEARCH_OBSERVED_USAGE_REQUIRED")
        policy = request.get("model_budget_policy", {})
        legacy = isinstance(policy, Mapping) and policy == model_budget_policy()
        total_cap = TOTAL_TOKEN_CAP if legacy else CURRENT_TOTAL_TOKEN_CAP
        output_cap = NATIVE_OUTPUT_TOKEN_CAP if legacy else CURRENT_NATIVE_OUTPUT_TOKEN_CAP
        if output > min(request["max_output_tokens"], output_cap) or total > total_cap:
            raise ValueError("NATIVE_RESEARCH_OBSERVED_TOKEN_BUDGET_EXCEEDED")
        inputs = json.loads(request["input"]) if "input" in request else {}
        if not isinstance(inputs, dict):
            inputs = {"input": inputs}
        self.record["token_budget_warnings"] = token_budget_warnings(
            "native_hypothesis", usage, inputs, max_tokens=total_cap
        )
        return response


def compiled_task_request(episode, config, **compiler):
    """Build the exact request without starting a provider or any tool."""
    requests = []

    class CapturedRequest(Exception):
        pass

    def capture(request):
        requests.append(normalized(request))
        raise CapturedRequest()

    try:
        SupportedNativeWorkloads(capture).generate_hypotheses(episode, config, **compiler)
    except CapturedRequest:
        pass
    if len(requests) != 1:
        raise ValueError("EXACT_ONE_PASSIVE_TASK_REQUEST_REQUIRED")
    return requests[0]
