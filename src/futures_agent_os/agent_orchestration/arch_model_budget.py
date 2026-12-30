"""User-authorized ARCH single-call budgets; aggregate graph limits are separate."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

TOTAL_TOKEN_CAP = 32_000  # Frozen legacy qualification identity.
CURRENT_TOTAL_TOKEN_CAP = 50_000
SYNTHESIS_TOTAL_TOKEN_CAP = 50_000
STRATEGY_TOTAL_TOKEN_CAP = 50_000
WARNING_TOKEN_THRESHOLD = 28_000
NATIVE_OUTPUT_TOKEN_CAP = 4_000
SPECIALIST_CALLS = 7
MAIN_CALLS = 2
SPECIALIST_AGGREGATE_TOKEN_CAP = SPECIALIST_CALLS * TOTAL_TOKEN_CAP
GRAPH_AGGREGATE_TOKEN_CAP = (MAIN_CALLS + SPECIALIST_CALLS) * TOTAL_TOKEN_CAP


def model_budget_policy(role: str | None = None, max_tokens: int | None = TOTAL_TOKEN_CAP) -> dict[str, object]:
    # Null is an explicit Main selector opt-in, never a missing/default budget.
    if max_tokens is None:
        if role != "main_select":
            raise ValueError("only main_select permits no local total token cap")
        return {
            **model_budget_policy(),
            "version": "arch-main-select-unbounded-local-total/1",
            "role": role,
            "max_total_tokens": None,
            "graph_aggregate_token_cap": None,
            "uncapped_roles": ["main_select"],
            "bounded_calls_aggregate_token_cap": {
                "specialists": SPECIALIST_AGGREGATE_TOKEN_CAP,
                "main_synthesize": "RESOLVED_PROFILE_CAP",
            },
            "aggregate_basis": "BOUNDED_CALLS_EXCLUDE_EXPLICITLY_UNCAPPED_MAIN_SELECT",
            "provider_hard_token_cap": "NOT_EXPOSED",
            "local_total_token_cap": "NONE",
        }
    # Preserve every legacy profile identity unless a supported role explicitly opts in.
    if role == "strategy" and type(max_tokens) is int and TOTAL_TOKEN_CAP < max_tokens <= STRATEGY_TOTAL_TOKEN_CAP:
        return {
            **model_budget_policy(),
            "version": "arch-strategy-token-budget/1",
            "role": role,
            "max_total_tokens": max_tokens,
            "specialist_aggregate_token_cap": SPECIALIST_AGGREGATE_TOKEN_CAP + max_tokens - TOTAL_TOKEN_CAP,
            "graph_aggregate_token_cap": GRAPH_AGGREGATE_TOKEN_CAP + max_tokens - TOTAL_TOKEN_CAP,
            "aggregate_basis": "EXISTING_CALL_COUNTS_WITH_EXPLICIT_STRATEGY_CAP",
        }
    if (
        type(max_tokens) is int
        and TOTAL_TOKEN_CAP < max_tokens <= CURRENT_TOTAL_TOKEN_CAP
        and role != "main_synthesize"
    ):
        return {
            **model_budget_policy(),
            "version": "arch-single-call-token-budget/3",
            "role": role,
            "max_total_tokens": max_tokens,
            "specialist_aggregate_token_cap": SPECIALIST_CALLS * CURRENT_TOTAL_TOKEN_CAP,
            "graph_aggregate_token_cap": (MAIN_CALLS + SPECIALIST_CALLS) * CURRENT_TOTAL_TOKEN_CAP,
            "aggregate_basis": "CURRENT_CALL_COUNTS_TIMES_AUTHORIZED_SINGLE_CALL_CAP",
        }
    if max_tokens > TOTAL_TOKEN_CAP:
        if role != "main_synthesize" or type(max_tokens) is not int or max_tokens > SYNTHESIS_TOTAL_TOKEN_CAP:
            raise ValueError("unsupported role-specific model budget")
        return {
            **model_budget_policy(),
            "version": "arch-main-synthesis-token-budget/1",
            "role": role,
            "max_total_tokens": max_tokens,
            "graph_aggregate_token_cap": GRAPH_AGGREGATE_TOKEN_CAP + max_tokens - TOTAL_TOKEN_CAP,
            "aggregate_basis": "EXISTING_CALL_COUNTS_WITH_EXPLICIT_MAIN_SYNTHESIS_CAP",
        }
    return {
        "version": "arch-single-call-token-budget/2",
        "max_total_tokens": TOTAL_TOKEN_CAP,
        "warning_total_tokens": WARNING_TOKEN_THRESHOLD,
        "warning_effect": "OBSERVABILITY_ONLY_NONBLOCKING",
        "native_max_output_tokens": NATIVE_OUTPUT_TOKEN_CAP,
        "specialist_calls": SPECIALIST_CALLS,
        "main_calls": MAIN_CALLS,
        "specialist_aggregate_token_cap": SPECIALIST_AGGREGATE_TOKEN_CAP,
        "graph_aggregate_token_cap": GRAPH_AGGREGATE_TOKEN_CAP,
        "aggregate_basis": "EXISTING_CALL_COUNTS_TIMES_AUTHORIZED_SINGLE_CALL_CAP",
    }


def token_budget_warnings(
    role: str, usage: Mapping[str, Any], inputs: Mapping[str, Any], *, max_tokens: int | None = TOTAL_TOKEN_CAP
) -> list[dict[str, Any]]:
    """Called only after exact nonnegative, consistent usage has been validated."""
    if usage["totalTokens"] < WARNING_TOKEN_THRESHOLD:
        return []

    def size(value: object) -> int:
        return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())

    fields = {key: size(value) for key, value in inputs.items()}
    return [
        {
            "code": "ARCH_TOKEN_BUDGET_WARNING",
            "role": role,
            "input_tokens": usage["inputTokens"],
            "output_tokens": usage["outputTokens"],
            "total_tokens": usage["totalTokens"],
            "warning_total_tokens": WARNING_TOKEN_THRESHOLD,
            "max_total_tokens": max_tokens,
            "nonblocking": True,
            "input_bytes_scope": "SERIALIZED_CONTEXT_EXCLUDES_PROVIDER_INSTRUCTIONS_AND_SCHEMA",
            "input_bytes": size(inputs),
            "input_field_bytes": fields,
        }
    ]
