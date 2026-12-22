"""ChatGPT-session Codex App Server adapter for bounded MVP-R turns.

Each provider invocation uses an ephemeral thread in an empty read-only
directory. Codex dynamic tools are used only to capture one typed request; the
deterministic SerialResearchLoop executes that request after the turn. All
built-in Codex tool activity and model reroutes fail closed.
"""

from __future__ import annotations

import json
import math
import re
from enum import StrEnum
import tempfile
from time import perf_counter_ns
from collections.abc import Callable, Mapping
from threading import Event, Lock, Timer
from typing import Any, cast

from openai_codex import CodexError
from openai_codex.errors import TransportClosedError, ServerBusyError, InternalRpcError, JsonRpcError
from openai_codex.client import CodexClient, CodexConfig
from openai_codex.models import JsonValue as CodexJsonValue

from futures_agent_os.research_experiment.mvp_validation import (
    ModelInvocation,
    ModelTurn,
    ModelTurnKind,
    ModelUsage,
    ResearchConclusion,
    ToolCall,
)
from futures_agent_os.research_experiment.mvp_pivot_critic import (
    PivotCriticModelTurn,
    PivotCriticRequest,
    PivotCriticReview,
)
from futures_agent_os.shared_kernel import canonical_json_text
from futures_agent_os.shared_kernel.observability import JsonValue

from .provider_environment import (
    empty_tool_config_overrides,
    empty_tool_environment_binding,
    verify_empty_tool_environment,
)

from .research_model_payload import (
    CONCLUSION_SCHEMA,
    PIVOT_CONCLUSION_SCHEMA,
    PIVOT_CRITIQUE_SCHEMA,
    agent_episode_input,
)


CodexTurnTransport = Callable[[Mapping[str, object]], Mapping[str, object]]
_PASSIVE_ITEM_TYPES = frozenset({"agentMessage", "reasoning", "userMessage", "dynamicToolCall"})


class LocalProviderDeadlineExceeded(TimeoutError):
    """The local invocation timer fired; no backend disconnect is inferred."""

    timeout_origin = "LOCAL_TRANSPORT_TIMER"

    def __init__(self, wait_stage: str, original_error_type: str) -> None:
        super().__init__("Local provider invocation deadline expired")
        self.wait_stage = wait_stage
        self.original_error_type = original_error_type


class AvailabilityIssue(StrEnum):
    WORKSPACE_ROUTING_UNAVAILABLE = "WORKSPACE_ROUTING_UNAVAILABLE"
    TRANSPORT_UNAVAILABLE = "TRANSPORT_UNAVAILABLE"
    LOCAL_TIMEOUT = "LOCAL_TIMEOUT"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"


AVAILABILITY_ISSUES = frozenset(item.value for item in AvailabilityIssue)
NON_AVAILABILITY_CODES = frozenset(
    {
        "badRequest",
        "contextWindowExceeded",
        "unauthorized",
        "sandboxError",
        "usageLimitExceeded",
        "sessionBudgetExceeded",
        "cyberPolicy",
        "threadRollbackFailed",
    }
)
TRANSPORT_FAILURE_CODES = frozenset(
    {"httpConnectionFailed", "responseStreamConnectionFailed", "responseStreamDisconnected"}
)
PROVIDER_FAILURE_CODES = frozenset({"serverOverloaded", "internalServerError", "responseTooManyFailedAttempts"})
SDK_FAILURE_CODES = NON_AVAILABILITY_CODES | TRANSPORT_FAILURE_CODES | PROVIDER_FAILURE_CODES | {"other", "NOT_EXPOSED"}


def known_availability(value: object) -> str | None:
    return value if isinstance(value, str) and value in AVAILABILITY_ISSUES else None


def most_specific_availability(*values: str | None) -> str | None:
    for issue in (
        AvailabilityIssue.WORKSPACE_ROUTING_UNAVAILABLE,
        AvailabilityIssue.TRANSPORT_UNAVAILABLE,
        AvailabilityIssue.PROVIDER_UNAVAILABLE,
        AvailabilityIssue.LOCAL_TIMEOUT,
    ):
        if issue.value in values:
            return issue.value
    return None


def _sdk_error_code(error: object) -> str | None:
    if not isinstance(error, Mapping):
        return None
    info = error.get("codexErrorInfo", error.get("code"))
    if isinstance(info, str):
        return info if info in SDK_FAILURE_CODES else None
    if isinstance(info, Mapping):
        names = [name for name in SDK_FAILURE_CODES if name in info]
        if len(names) == 1 and isinstance(info[names[0]], Mapping):
            return names[0]
    return None


def sdk_error_availability(error: object) -> str | None:
    """Classify only official SDK error fields; never retain their prose."""
    if not isinstance(error, Mapping):
        return None
    code = _sdk_error_code(error)
    if code in NON_AVAILABILITY_CODES:
        return None
    for field in ("message", "additionalDetails"):
        value = error.get(field)
        if isinstance(value, str) and re.search(
            r"(?:^|sampling_error=)workspace routing discovery (?:timed out|failed)(?:$|[\s;,])", value.lower()
        ):
            return AvailabilityIssue.WORKSPACE_ROUTING_UNAVAILABLE.value
    if code in TRANSPORT_FAILURE_CODES:
        return AvailabilityIssue.TRANSPORT_UNAVAILABLE.value
    if code in PROVIDER_FAILURE_CODES:
        return AvailabilityIssue.PROVIDER_UNAVAILABLE.value
    return None


def _rpc_codes(data: object, depth: int = 0) -> set[str]:
    if depth > 8:
        return set()
    if isinstance(data, str):
        return {data} if data in SDK_FAILURE_CODES else set()
    if not isinstance(data, Mapping):
        return set()
    codes = {
        code for code in SDK_FAILURE_CODES if code in data and (data[code] is None or isinstance(data[code], Mapping))
    }
    for key in ("codexErrorInfo", "codex_error_info", "errorInfo", "code", "error", "data"):
        if key in data:
            codes.update(_rpc_codes(data[key], depth + 1))
    return codes


def _rpc_non_availability(error: Exception) -> bool:
    return isinstance(error, JsonRpcError) and (
        type(error.code) is int
        and error.code in {-32700, -32600, -32601, -32602}
        or bool(_rpc_codes(error.data) & NON_AVAILABILITY_CODES)
    )


def exception_availability(error: Exception) -> str | None:
    # An explicit final RPC contract/auth/quota failure defeats earlier retry
    # observations, including annotations on a legacy/shared exception object.
    if _rpc_non_availability(error):
        return None
    observed = known_availability(getattr(error, "availability_issue", None))
    if observed is not None:
        return observed
    if getattr(error, "timeout_origin", None) == "LOCAL_TRANSPORT_TIMER":
        return AvailabilityIssue.LOCAL_TIMEOUT.value
    if isinstance(error, TransportClosedError):
        return AvailabilityIssue.TRANSPORT_UNAVAILABLE.value
    if isinstance(error, JsonRpcError):
        codes = _rpc_codes(error.data)
        if codes & TRANSPORT_FAILURE_CODES:
            return AvailabilityIssue.TRANSPORT_UNAVAILABLE.value
        if codes & PROVIDER_FAILURE_CODES:
            return AvailabilityIssue.PROVIDER_UNAVAILABLE.value
        details = error.data.get("additionalDetails") if isinstance(error.data, Mapping) else None
        issue = sdk_error_availability({"message": error.message, "additionalDetails": details})
        if issue is not None:
            return issue
    if isinstance(error, (ServerBusyError, InternalRpcError)):
        return AvailabilityIssue.PROVIDER_UNAVAILABLE.value
    return None


def receipt_non_availability(response: object) -> bool:
    return isinstance(response, Mapping) and bool(_rpc_codes(response.get("provider_failure")) & NON_AVAILABILITY_CODES)


def receipt_availability(response: Mapping[str, object]) -> str | None:
    # Successful/retried-success or malformed validation receipts cannot become outages.
    provenance = response.get("timeout_provenance")
    local = isinstance(provenance, Mapping) and provenance.get("origin") == "LOCAL_TRANSPORT_TIMER"
    status = response.get("status")
    if not local and (not isinstance(status, str) or status not in {"failed", "timed_out", "timedOut"}):
        return None
    failure = response.get("provider_failure")
    code_value = failure.get("code") if isinstance(failure, Mapping) else None
    code = code_value if isinstance(code_value, str) and code_value in SDK_FAILURE_CODES else None
    if code in NON_AVAILABILITY_CODES:
        return AvailabilityIssue.LOCAL_TIMEOUT.value if local else None
    if failure is not None and (not isinstance(failure, Mapping) or code is None):
        return AvailabilityIssue.LOCAL_TIMEOUT.value if local else None
    observed = response.get("availability_issue")
    if isinstance(observed, str) and observed in AVAILABILITY_ISSUES:
        return observed
    if local:
        return AvailabilityIssue.LOCAL_TIMEOUT.value
    if code in TRANSPORT_FAILURE_CODES:
        return AvailabilityIssue.TRANSPORT_UNAVAILABLE.value
    return AvailabilityIssue.PROVIDER_UNAVAILABLE.value


class LocalWireSerializationError(ValueError):
    """A frozen local value cannot cross the official SDK JSON boundary."""


def _sdk_json_copy(value: object) -> object:
    """Thaw frozen contract values into ordinary finite JSON for the SDK only."""

    if value is None or type(value) in {str, int, bool}:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise LocalWireSerializationError("SDK JSON value must be finite")
        return value
    if type(value) in {tuple, list}:
        return [_sdk_json_copy(item) for item in cast(tuple[object, ...] | list[object], value)]
    if isinstance(value, Mapping):
        if any(type(key) is not str for key in value):
            raise LocalWireSerializationError("SDK JSON object keys must be text")
        return {cast(str, key): _sdk_json_copy(item) for key, item in value.items()}
    raise LocalWireSerializationError("SDK JSON value has an unsupported local type")


class OfficialCodexAppServerTransport:
    """Invoke the pinned official SDK without reading or copying login files."""

    def __init__(self, *, codex_bin: str | None = None) -> None:
        self.codex_bin = codex_bin

    def __call__(self, payload: Mapping[str, object]) -> Mapping[str, object]:
        started_at_ns = perf_counter_ns()
        dynamic_calls: list[dict[str, object]] = []
        server_requests: list[str] = []

        def approval_handler(method: str, params: dict[str, CodexJsonValue] | None) -> dict[str, CodexJsonValue]:
            server_requests.append(method)
            if method == "item/tool/call" and params is not None:
                dynamic_calls.append(
                    {
                        "call_id": params.get("callId"),
                        "name": params.get("tool"),
                        "arguments": params.get("arguments"),
                    }
                )
                return {
                    "contentItems": [
                        {
                            "type": "inputText",
                            "text": "Tool request recorded. The deterministic owner will execute it after this turn.",
                        }
                    ],
                    "success": False,
                }
            # Defense in depth: the SDK default accepts command/file approvals.
            return {"decision": "decline"}

        tool_free = "expected_provider_environment" in payload
        if tool_free and _sequence(payload["tools"]):
            raise CodexError("Empty provider environment requires an empty tool contract")
        if tool_free and payload["expected_provider_environment"] != empty_tool_environment_binding():
            raise CodexError("Provider environment differs from requested profile")
        environment_overrides = empty_tool_config_overrides() if tool_free else ()
        with tempfile.TemporaryDirectory(prefix="fao-mvp-r-codex-") as cwd:
            config = CodexConfig(
                cwd=cwd,
                codex_bin=self.codex_bin,
                config_overrides=(f'model_reasoning_effort="{payload["effort"]}"', *environment_overrides),
            )
            client = CodexClient(config, approval_handler=approval_handler)
            timed_out = Event()
            deadline_lock = Lock()
            invocation_finished = False

            def finish_invocation() -> bool:
                nonlocal invocation_finished
                with deadline_lock:
                    invocation_finished = True
                    return timed_out.is_set()

            def close_on_timeout() -> None:
                # The SDK's initialize/request and notification waits have no
                # timeout. Closing its stdio process wakes every pending waiter.
                with deadline_lock:
                    if invocation_finished:
                        return
                    timed_out.set()
                try:
                    client.close()
                except CodexError, OSError, RuntimeError:
                    pass

            timer = Timer(cast(int, payload["timeout_seconds"]), close_on_timeout)
            timer.daemon = True
            timer.start()
            wait_stage = "startup"
            observed_availability: str | None = None
            try:
                client.start()
                if timed_out.is_set():
                    raise CodexError("Codex invocation exceeded deadline during startup")
                wait_stage = "initialize"
                client.initialize()
                if timed_out.is_set():
                    raise CodexError("Codex invocation exceeded deadline during initialization")
                wait_stage = "environment_verification"
                environment_receipt = (
                    verify_empty_tool_environment(client, cwd, environment_overrides) if tool_free else None
                )
                if timed_out.is_set():
                    raise CodexError("Codex invocation exceeded deadline during environment verification")
                thread_params: Any = {
                    "model": payload["model"],
                    "cwd": cwd,
                    "approvalPolicy": "never",
                    "sandbox": "read-only",
                    "ephemeral": True,
                    "baseInstructions": payload["instructions"],
                    "developerInstructions": payload.get(
                        "developer_instructions",
                        (
                            "Use only the supplied dynamic research tools. Call at most one tool in this turn. "
                            "Never use shell, files, web, MCP, skills, collaboration, or computer tools. "
                            "If a dynamic tool is called, stop research after the request is recorded and return "
                            "a schema-valid DEFER placeholder; the caller ignores that placeholder and executes "
                            "the request deterministically. Otherwise return the final grounded conclusion."
                        ),
                    ),
                    "dynamicTools": payload["tools"],
                    "config": {} if tool_free else {"mcp_servers": {}},
                }
                wait_stage = "thread_creation"
                started = client.thread_start(cast(Any, _sdk_json_copy(thread_params)))
                if timed_out.is_set():
                    raise CodexError("Codex invocation exceeded deadline during thread creation")
                started_metadata = cast(Any, started).model_dump(mode="json", by_alias=True)
                turn_params: Any = {
                    "effort": payload["effort"],
                    "sandboxPolicy": {"type": "readOnly"},
                    "outputSchema": payload["output_schema"],
                }
                wait_stage = "turn_creation"
                turn = client.turn_start(
                    started.thread.id,
                    cast(str, payload["input"]),
                    cast(Any, _sdk_json_copy(turn_params)),
                )
                if timed_out.is_set():
                    raise CodexError("Codex invocation exceeded deadline during turn creation")
                provider_turn_started = True
                turn_metadata = cast(Any, turn.turn).model_dump(mode="json", by_alias=True)
                item_types: list[str] = []
                final_texts: list[str] = []
                reroutes: list[dict[str, object]] = []
                usage: dict[str, object] | None = None
                status = "unknown"
                completed: dict[str, object] = {}
                while True:
                    wait_stage = "turn_notification"
                    event = client.next_turn_notification(turn.turn.id)
                    if event.method == "item/completed":
                        item = cast(Any, event.payload).item.model_dump(mode="json", by_alias=True)
                        item_type = item.get("type")
                        if type(item_type) is str:
                            item_types.append(item_type)
                        if item_type == "agentMessage" and type(item.get("text")) is str:
                            final_texts.append(item["text"])
                    elif event.method == "thread/tokenUsage/updated":
                        usage = cast(Any, event.payload).token_usage.last.model_dump(mode="json", by_alias=True)
                    elif event.method == "model/rerouted":
                        reroutes.append(cast(Any, event.payload).model_dump(mode="json", by_alias=True))
                    elif event.method == "error":
                        notification = cast(Any, event.payload).model_dump(mode="json", by_alias=True)
                        if (
                            notification.get("turnId") == turn.turn.id
                            and notification.get("threadId") == started.thread.id
                        ):
                            issue = sdk_error_availability(notification.get("error"))
                            if issue is not None:
                                observed_availability = most_specific_availability(observed_availability, issue)
                    elif event.method == "turn/completed":
                        completed = cast(Any, event.payload).turn.model_dump(mode="json", by_alias=True)
                        status_value = completed.get("status")
                        status = status_value if type(status_value) is str else "unknown"
                        break
                local_deadline_observed = finish_invocation()
                result: dict[str, object] = {
                    "response_id": turn.turn.id,
                    "model": started.model,
                    "model_provider": started.model_provider,
                    "status": status,
                    "usage": usage,
                    "final_texts": final_texts,
                    "dynamic_calls": dynamic_calls,
                    "server_requests": server_requests,
                    "item_types": item_types,
                    "reroutes": reroutes,
                    "timed_out": local_deadline_observed,
                    "latencyMs": (perf_counter_ns() - started_at_ns) // 1_000_000,
                    "provider_turn_started": provider_turn_started,
                    "provider_response_observed": True,
                    "cost_mode": "SUBSCRIPTION_UNAVAILABLE",
                    "cost_available": False,
                    "cost_amount": None,
                }
                if local_deadline_observed:
                    result["timeout_provenance"] = {
                        "origin": "LOCAL_TRANSPORT_TIMER",
                        "wait_stage": wait_stage,
                        "original_error_type": "NO_EXCEPTION_RECEIPT_RETURNED",
                    }
                if environment_receipt is not None:
                    result["provider_environment"] = environment_receipt
                if completed.get("error") is not None:
                    result["provider_failure"] = _bounded_provider_failure(completed["error"])
                if local_deadline_observed or status in {"failed", "timed_out", "timedOut"}:
                    invalid_request = _sdk_error_code(completed.get("error")) in NON_AVAILABILITY_CODES
                    if invalid_request:
                        issue = AvailabilityIssue.LOCAL_TIMEOUT.value if local_deadline_observed else None
                    else:
                        issue = most_specific_availability(
                            sdk_error_availability(completed.get("error")), observed_availability
                        )
                        if issue is None:
                            issue = receipt_availability(result)
                    if issue is not None:
                        result["availability_issue"] = issue
                try:
                    actual_effort = _actual_reasoning_effort(started_metadata, turn_metadata, completed)
                except PermissionError:
                    result["reasoning_effort_error"] = "EFFORT_METADATA_CONFLICT"
                else:
                    if actual_effort is not None:
                        result["reasoning_effort"] = actual_effort
                return result
            except Exception as error:
                if finish_invocation():
                    deadline_error = LocalProviderDeadlineExceeded(wait_stage, type(error).__name__)
                    if observed_availability is not None:
                        setattr(deadline_error, "availability_issue", observed_availability)
                    raise deadline_error from error
                if (
                    observed_availability is not None
                    and isinstance(error, (TransportClosedError, ServerBusyError, InternalRpcError, JsonRpcError))
                    and not _rpc_non_availability(error)
                ):
                    # Preserve SDK type/args without mutating a shared SDK error
                    # instance that another waiter or request might reuse.
                    annotated = (
                        type(error)(error.code, error.message, error.data)
                        if isinstance(error, JsonRpcError)
                        else type(error)(*error.args)
                    )
                    setattr(annotated, "availability_issue", observed_availability)
                    raise annotated from error
                raise
            finally:
                finish_invocation()
                timer.cancel()
                try:
                    client.close()
                except CodexError, OSError, RuntimeError:
                    # Cleanup cannot replace a completed receipt or the primary
                    # invocation failure. A late timer cannot change either.
                    pass


class CodexAppServerProvider:
    """Translate one isolated App Server turn into the domain model port."""

    def __init__(self, transport: CodexTurnTransport) -> None:
        self._transport = transport

    @classmethod
    def official(cls) -> CodexAppServerProvider:
        return cls(OfficialCodexAppServerTransport())

    def respond(self, invocation: ModelInvocation) -> ModelTurn:
        try:
            response = self._transport(self._request_payload(invocation))
        except CodexError, OSError, RuntimeError:
            return self._failure(invocation, "CODEX_PROVIDER_FAILED")
        try:
            return self._parse_response(response, invocation)
        except json.JSONDecodeError:
            return self._failure(invocation, "CODEX_RESPONSE_INVALID_JSON")
        except PermissionError:
            return self._failure(invocation, "CODEX_RESPONSE_POLICY_VIOLATION")
        except (KeyError, TypeError, ValueError) as error:
            return self._failure(invocation, _contract_failure_code("CODEX_RESPONSE", error))

    def respond_pivot_critic(
        self,
        *,
        request: PivotCriticRequest,
        model_id: str,
        reasoning_effort: str,
        instructions: str,
        timeout_seconds: int,
    ) -> PivotCriticModelTurn:
        if (
            type(request) is not PivotCriticRequest
            or not model_id.strip()
            or reasoning_effort not in {"low", "medium", "high"}
            or not instructions.strip()
            or type(timeout_seconds) is not int
            or timeout_seconds < 1
        ):
            raise ValueError("Pivot Critic invocation requires frozen request and model settings")
        try:
            response = self._transport(
                {
                    "model": model_id,
                    "effort": reasoning_effort,
                    "instructions": instructions,
                    "developer_instructions": (
                        "Review only the supplied future-blind research proposal and deterministic family evidence. "
                        "Never use tools, shell, files, web, MCP, skills, collaboration, or computer access. "
                        "Return exactly one schema-valid independent ACCEPT or VETO review."
                    ),
                    "input": "PIVOT CRITIC REQUEST (contains no future reveal):\n"
                    + canonical_json_text(request.payload()),
                    "tools": (),
                    "output_schema": PIVOT_CRITIQUE_SCHEMA,
                    "timeout_seconds": timeout_seconds,
                }
            )
        except CodexError, OSError, RuntimeError:
            return PivotCriticModelTurn(
                "codex-critic-response-unparseable",
                model_id,
                ModelUsage(0, 0, 0, 0, 0),
                None,
                "CODEX_CRITIC_PROVIDER_FAILED",
            )
        try:
            return self._parse_pivot_critic_response(response, request, model_id)
        except json.JSONDecodeError:
            code = "CODEX_CRITIC_RESPONSE_INVALID_JSON"
        except PermissionError:
            code = "CODEX_CRITIC_RESPONSE_POLICY_VIOLATION"
        except (KeyError, TypeError, ValueError) as error:
            code = _contract_failure_code("CODEX_CRITIC_RESPONSE", error)
        return PivotCriticModelTurn(
            "codex-critic-response-unparseable",
            model_id,
            ModelUsage(0, 0, 0, 0, 0),
            None,
            code,
        )

    @staticmethod
    def _failure(invocation: ModelInvocation, code: str) -> ModelTurn:
        return ModelTurn(
            "codex-response-unparseable",
            invocation.config.model_id,
            ModelTurnKind.FAILED,
            ModelUsage(0, 0, 0, 0, 0),
            failure_code=code,
        )

    @staticmethod
    def _request_payload(invocation: ModelInvocation) -> dict[str, object]:
        return {
            "model": invocation.config.model_id,
            "effort": invocation.config.reasoning_effort.value,
            "instructions": invocation.instructions,
            "input": agent_episode_input(invocation),
            "tools": tuple(
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "inputSchema": json.loads(tool.parameters_json),
                }
                for tool in invocation.tools
            ),
            "output_schema": (
                PIVOT_CONCLUSION_SCHEMA
                if invocation.config.resolved_profile.output_schema_binding == "mvp-r.pivot-conclusion.v1"
                else CONCLUSION_SCHEMA
            ),
            "timeout_seconds": invocation.config.timeout_seconds,
        }

    def _parse_response(self, response: Mapping[str, object], invocation: ModelInvocation) -> ModelTurn:
        response_id = _required_str(response, "response_id")
        model = _required_str(response, "model")
        usage = _usage(_mapping(response.get("usage")))
        if response.get("timed_out") is True:
            return ModelTurn(response_id, model, ModelTurnKind.FAILED, usage, failure_code="PROVIDER_TIMEOUT")
        if response.get("status") != "completed":
            return ModelTurn(response_id, model, ModelTurnKind.FAILED, usage, failure_code="CODEX_TURN_INCOMPLETE")
        if response.get("model_provider") != "openai" or _sequence(response.get("reroutes")):
            return ModelTurn(response_id, model, ModelTurnKind.FAILED, usage, failure_code="MODEL_VERSION_MISMATCH")
        server_requests = tuple(_required_text(value) for value in _sequence(response.get("server_requests")))
        if any(method != "item/tool/call" for method in server_requests):
            return ModelTurn(
                response_id, model, ModelTurnKind.FAILED, usage, failure_code="CODEX_TOOL_SURFACE_VIOLATION"
            )
        item_types = tuple(_required_text(value) for value in _sequence(response.get("item_types")))
        if any(item_type not in _PASSIVE_ITEM_TYPES for item_type in item_types):
            return ModelTurn(
                response_id, model, ModelTurnKind.FAILED, usage, failure_code="CODEX_TOOL_SURFACE_VIOLATION"
            )
        calls = _sequence(response.get("dynamic_calls"))
        if len(calls) > 1:
            return ModelTurn(
                response_id, model, ModelTurnKind.FAILED, usage, failure_code="PARALLEL_TOOL_CALL_REJECTED"
            )
        if calls:
            call = _mapping(calls[0])
            return ModelTurn(
                response_id,
                model,
                ModelTurnKind.TOOL_CALL,
                usage,
                tool_call=ToolCall(
                    _required_str(call, "call_id"),
                    _required_str(call, "name"),
                    _freeze_json(call["arguments"]),
                ),
            )
        texts = _sequence(response.get("final_texts"))
        if len(texts) != 1:
            return ModelTurn(response_id, model, ModelTurnKind.FAILED, usage, failure_code="FINAL_OUTPUT_MISSING")
        conclusion = ResearchConclusion.hydrate(_mapping(_freeze_json(json.loads(_required_text(texts[0])))))
        return ModelTurn(response_id, model, ModelTurnKind.FINAL, usage, conclusion=conclusion)

    def _parse_pivot_critic_response(
        self,
        response: Mapping[str, object],
        request: PivotCriticRequest,
        expected_model_id: str,
    ) -> PivotCriticModelTurn:
        response_id = _required_str(response, "response_id")
        model = _required_str(response, "model")
        usage = _usage(_mapping(response.get("usage")))

        def failed(code: str) -> PivotCriticModelTurn:
            return PivotCriticModelTurn(response_id, model, usage, None, code)

        if response.get("timed_out") is True:
            return failed("PROVIDER_TIMEOUT")
        if response.get("status") != "completed":
            return failed("CODEX_TURN_INCOMPLETE")
        if (
            model != expected_model_id
            or response.get("model_provider") != "openai"
            or _sequence(response.get("reroutes"))
        ):
            return failed("MODEL_VERSION_MISMATCH")
        if _sequence(response.get("server_requests")) or _sequence(response.get("dynamic_calls")):
            return failed("CODEX_TOOL_SURFACE_VIOLATION")
        item_types = tuple(_required_text(value) for value in _sequence(response.get("item_types")))
        if any(item_type not in _PASSIVE_ITEM_TYPES for item_type in item_types):
            return failed("CODEX_TOOL_SURFACE_VIOLATION")
        texts = _sequence(response.get("final_texts"))
        if len(texts) != 1:
            return failed("FINAL_OUTPUT_MISSING")
        review = PivotCriticReview.hydrate(_mapping(_freeze_json(json.loads(_required_text(texts[0])))))
        review.verify_request(request)
        return PivotCriticModelTurn(response_id, model, usage, review, None)


def _usage(value: Mapping[str, object]) -> ModelUsage:
    input_tokens = _nonnegative_int(value.get("inputTokens"))
    output_tokens = _nonnegative_int(value.get("outputTokens"))
    total_tokens = _nonnegative_int(value.get("totalTokens"))
    if total_tokens != input_tokens + output_tokens:
        raise ValueError("Codex token total is inconsistent")
    return ModelUsage(
        input_tokens,
        output_tokens,
        _nonnegative_int(value.get("reasoningOutputTokens")),
        _nonnegative_int(value.get("cacheWriteInputTokens")),
        0,
    )


def _actual_reasoning_effort(*metadata: Mapping[str, object]) -> str | None:
    """Read only effort echoed by official start/turn completion metadata."""

    observed: list[str] = []
    for value in metadata:
        for key in ("reasoningEffort", "reasoning_effort", "effort"):
            candidate = value.get(key)
            if candidate is not None:
                observed.append(_required_text(candidate))
        reasoning = value.get("reasoning")
        if isinstance(reasoning, Mapping) and reasoning.get("effort") is not None:
            observed.append(_required_text(reasoning["effort"]))
    if not observed:
        return None
    if any(value not in {"low", "medium", "high", "xhigh"} for value in observed) or len(set(observed)) != 1:
        raise PermissionError("Codex metadata does not prove one exact reasoning effort")
    return observed[0]


def _freeze_json(value: object) -> JsonValue:
    if value is None or type(value) in {str, int, bool}:
        return cast(JsonValue, value)
    if type(value) is list:
        return tuple(_freeze_json(item) for item in cast(list[object], value))
    if isinstance(value, Mapping):
        if any(type(key) is not str for key in value):
            raise TypeError("Codex JSON object keys must be text")
        return {cast(str, key): _freeze_json(item) for key, item in value.items()}
    raise TypeError("Codex JSON must be finite and exact")


def _contract_failure_code(prefix: str, error: KeyError | TypeError | ValueError) -> str:
    """Map parser exceptions to non-sensitive, stable diagnostic buckets."""

    message = str(error)
    if any(fragment in message for fragment in ("numeric claims", "hypothesis prose")):
        suffix = "PROSE_DIGITS"
    elif any(fragment in message for fragment in ("evidence pointer", "JSON Pointer")):
        suffix = "GROUNDING_POINTER_SHAPE"
    elif any(fragment in message for fragment in ("numeric grounding", "numeric claim", "numeric span")):
        suffix = "NUMERIC_GROUNDING"
    elif any(fragment in message for fragment in ("token", "usage")):
        suffix = "USAGE_INVALID"
    elif any(fragment in message for fragment in ("conclusion", "hypothesis", "grounded claim", "keys are not exact")):
        suffix = "PAYLOAD_SHAPE"
    else:
        suffix = "CONTRACT_VIOLATION"
    return f"{prefix}_{suffix}"


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(type(key) is not str for key in value):
        raise TypeError("Codex object must be string-keyed")
    return value


def _sequence(value: object) -> tuple[object, ...] | list[object]:
    if type(value) not in {tuple, list}:
        raise TypeError("Codex collection must be a sequence")
    return cast(tuple[object, ...] | list[object], value)


def _required_str(value: Mapping[str, object], key: str) -> str:
    return _required_text(value[key])


def _required_text(value: object) -> str:
    if type(value) is not str or not value:
        raise TypeError("Codex value must be non-empty text")
    return value


def _nonnegative_int(value: object) -> int:
    if type(value) is not int or value < 0:
        raise TypeError("Codex token usage must be a non-negative integer")
    return value


__all__ = ["CodexAppServerProvider", "CodexTurnTransport", "OfficialCodexAppServerTransport"]


def _bounded_provider_failure(error: object) -> dict[str, object]:
    """Retain allowlisted SDK error structure, never free-text error messages."""
    result: dict[str, object] = {
        "stage": "PROVIDER_TURN_COMPLETED",
        "error_observed": True,
        "code": "NOT_EXPOSED",
        "http_status": None,
    }
    if not isinstance(error, Mapping):
        return result
    info = error.get("codexErrorInfo", error.get("code"))
    code = _sdk_error_code(error)
    if code is not None:
        result["code"] = code
    if isinstance(info, Mapping):
        value = info.get(code) if code is not None else None
        if isinstance(value, Mapping):
            status = value.get("httpStatusCode")
            if type(status) is int and 400 <= status <= 599:
                result["http_status"] = status
        status = info.get("httpStatusCode")
        if type(status) is int and 400 <= status <= 599:
            result["http_status"] = status
    status = error.get("httpStatusCode")
    if type(status) is int and 400 <= status <= 599:
        result["http_status"] = status
    return result
