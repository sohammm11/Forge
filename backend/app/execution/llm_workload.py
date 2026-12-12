import hashlib
import json
import logging
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from app.adapters.simulator_adapter import (
    SimulatorAdapter,
    ToolClientError,
    ToolTimeoutError,
)
from app.core.config import settings
from app.database.models import Run
from app.execution.operations import LogicalOperationTracker
from app.journals.service import EffectJournal, EventJournal
from app.llm.base import (
    LLMFunctionResponse,
    LLMMessage,
    LLMProvider,
    LLMProviderError,
    LLMToolCall,
    LLMToolDeclaration,
)
from app.llm.gemini_provider import GeminiProvider

ALLOWED_TOOLS = frozenset({"create_resource", "get_resource", "list_resources"})
MAX_DATA_BYTES = 4096
MAX_RAW_ARGS_EVENT_BYTES = 1024


def _bounded_raw_args(raw_args: Any) -> dict[str, Any]:
    """Serialize raw tool arguments safely with a byte-accurate size cap."""
    try:
        encoded = json.dumps(raw_args, sort_keys=True, default=str, allow_nan=False)
    except (ValueError, TypeError, RecursionError) as exc:
        return {"truncated": True, "error": f"unserializable: {str(exc)[:256]}"}

    raw_bytes = encoded.encode("utf-8")
    byte_length = len(raw_bytes)
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    if byte_length <= MAX_RAW_ARGS_EVENT_BYTES:
        return {
            "value": json.loads(encoded),
            "truncated": False,
            "byte_length": byte_length,
            "sha256": sha256,
        }
    preview = raw_bytes[:MAX_RAW_ARGS_EVENT_BYTES].decode("utf-8", errors="ignore")
    return {
        "preview": preview,
        "truncated": True,
        "byte_length": byte_length,
        "sha256": sha256,
    }


class CreateResourceArgs(BaseModel):
    """Validated arguments for the create_resource tool."""

    model_config = ConfigDict(extra="forbid")

    resource_type: str = Field(min_length=1, max_length=128)
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("resource_type")
    @classmethod
    def _validate_resource_type(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("resource_type must not be empty or whitespace-only")
        return stripped

    @field_validator("data")
    @classmethod
    def _validate_data_size(cls, value: dict[str, Any]) -> dict[str, Any]:
        encoded = json.dumps(value, allow_nan=False)
        if len(encoded.encode("utf-8")) > MAX_DATA_BYTES:
            raise ValueError(f"data payload exceeds {MAX_DATA_BYTES} bytes")
        return value


class GetResourceArgs(BaseModel):
    """Validated arguments for the get_resource tool."""

    model_config = ConfigDict(extra="forbid")

    resource_id: UUID


class ListResourcesArgs(BaseModel):
    """Validated arguments for the list_resources tool."""

    model_config = ConfigDict(extra="forbid")


TOOL_DECLARATIONS: list[LLMToolDeclaration] = [
    LLMToolDeclaration(
        name="create_resource",
        description="Create a new external resource in the simulator.",
        parameters_schema={
            "type": "object",
            "properties": {
                "resource_type": {"type": "string"},
                "data": {"type": "object"},
            },
            "required": ["resource_type"],
        },
    ),
    LLMToolDeclaration(
        name="get_resource",
        description="Retrieve a single external resource by its UUID (read-only).",
        parameters_schema={
            "type": "object",
            "properties": {"resource_id": {"type": "string"}},
            "required": ["resource_id"],
        },
    ),
    LLMToolDeclaration(
        name="list_resources",
        description="List all external resources currently in the simulator (read-only).",
        parameters_schema={"type": "object", "properties": {}},
    ),
]


class ToolDispatcher:
    """Validates and executes LLM tool calls sequentially through FORGE boundaries."""

    def __init__(
        self,
        *,
        adapter: SimulatorAdapter,
        event_journal: EventJournal,
        effect_journal: EffectJournal,
        op_tracker: LogicalOperationTracker,
        fault_config: dict[str, Any],
    ) -> None:
        self._adapter = adapter
        self._events = event_journal
        self._effects = effect_journal
        self._ops = op_tracker
        self._fault_config = fault_config
        self.has_unknown_effect = False

    def dispatch(
        self, *, step_num: int, tool_call: LLMToolCall
    ) -> LLMFunctionResponse:
        """Validate and execute one tool call, returning a normalized function response."""
        self._events.record(
            "TOOL_CALL_REQUESTED",
            {
                "step_num": step_num,
                "llm_tool_call_id": tool_call.id,
                "tool_name": tool_call.name,
                "raw_args": _bounded_raw_args(tool_call.arguments),
            },
        )

        if tool_call.name not in ALLOWED_TOOLS:
            msg = f"Unknown tool {tool_call.name!r}."
            self._events.record(
                "TOOL_ARGUMENTS_REJECTED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": tool_call.name,
                    "reason": "unknown_tool",
                    "error": msg,
                },
            )
            self._events.record(
                "TOOL_RESULT_RETURNED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": tool_call.name,
                    "outcome": "validation_error",
                },
            )
            return LLMFunctionResponse(
                tool_call_id=tool_call.id,
                name=tool_call.name,
                response={"error": msg},
                provider_call_id=tool_call.provider_call_id,
            )

        try:
            if tool_call.name == "create_resource":
                validated = CreateResourceArgs.model_validate(tool_call.arguments)
            elif tool_call.name == "get_resource":
                validated = GetResourceArgs.model_validate(tool_call.arguments)
            else:
                validated = ListResourcesArgs.model_validate(tool_call.arguments)
        except (ValidationError, ValueError) as exc:
            msg = f"Invalid arguments for {tool_call.name}: {exc}"
            self._events.record(
                "TOOL_ARGUMENTS_REJECTED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": tool_call.name,
                    "reason": "invalid_arguments",
                    "error": msg[:512],
                },
            )
            self._events.record(
                "TOOL_RESULT_RETURNED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": tool_call.name,
                    "outcome": "validation_error",
                },
            )
            return LLMFunctionResponse(
                tool_call_id=tool_call.id,
                name=tool_call.name,
                response={"error": msg[:512]},
                provider_call_id=tool_call.provider_call_id,
            )

        self._events.record(
            "TOOL_ARGUMENTS_VALIDATED",
            {
                "step_num": step_num,
                "llm_tool_call_id": tool_call.id,
                "tool_name": tool_call.name,
                "validated_args": validated.model_dump(mode="json"),
            },
        )

        if tool_call.name == "get_resource":
            assert isinstance(validated, GetResourceArgs)
            res = self._adapter.get_resource(str(validated.resource_id))
            payload = {"found": res is not None, "resource": res}
            self._events.record(
                "TOOL_RESULT_RETURNED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": "get_resource",
                    "outcome": "success",
                },
            )
            return LLMFunctionResponse(
                tool_call_id=tool_call.id,
                name="get_resource",
                response=payload,
                provider_call_id=tool_call.provider_call_id,
            )

        if tool_call.name == "list_resources":
            resources = self._adapter.list_resources()
            payload = {"resource_count": len(resources), "resources": resources}
            self._events.record(
                "TOOL_RESULT_RETURNED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": "list_resources",
                    "outcome": "success",
                },
            )
            return LLMFunctionResponse(
                tool_call_id=tool_call.id,
                name="list_resources",
                response=payload,
                provider_call_id=tool_call.provider_call_id,
            )

        # Side-effecting tool: create_resource
        assert isinstance(validated, CreateResourceArgs)
        if self.has_unknown_effect:
            msg = (
                "Blocked create_resource: a prior side-effecting operation in this "
                "run has an UNKNOWN outcome. Inspect external state instead."
            )
            self._events.record(
                "TOOL_RESULT_RETURNED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": "create_resource",
                    "outcome": "blocked_due_to_prior_unknown",
                },
            )
            return LLMFunctionResponse(
                tool_call_id=tool_call.id,
                name="create_resource",
                response={"status": "BLOCKED_PRIOR_UNKNOWN", "message": msg},
                provider_call_id=tool_call.provider_call_id,
            )

        decision = self._ops.resolve_create_resource(
            resource_type=validated.resource_type,
            data=validated.data,
        )
        try:
            created = self._adapter.create_resource(
                event_journal=self._events,
                effect_journal=self._effects,
                tool_call_id=tool_call.id,
                attempt=decision.attempt,
                resource_type=validated.resource_type,
                data=validated.data,
                logical_operation_id=decision.logical_operation_id,
                canonical_args=decision.canonical_args,
                idempotency_key=decision.idempotency_key,
                fault_config=self._fault_config,
            )
            self._events.record(
                "TOOL_RESULT_RETURNED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": "create_resource",
                    "logical_operation_id": str(decision.logical_operation_id),
                    "outcome": "confirmed",
                },
            )
            return LLMFunctionResponse(
                tool_call_id=tool_call.id,
                name="create_resource",
                response={"status": "CONFIRMED", "resource": created},
                provider_call_id=tool_call.provider_call_id,
            )
        except ToolTimeoutError:
            self.has_unknown_effect = True
            self._events.record(
                "TOOL_RESULT_RETURNED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": "create_resource",
                    "logical_operation_id": str(decision.logical_operation_id),
                    "outcome": "unknown",
                },
            )
            return LLMFunctionResponse(
                tool_call_id=tool_call.id,
                name="create_resource",
                response={
                    "status": "UNKNOWN",
                    "message": (
                        "Request timed out; external outcome is UNKNOWN. "
                        "Do not assume failure."
                    ),
                },
                provider_call_id=tool_call.provider_call_id,
            )
        except ToolClientError as exc:
            self._events.record(
                "TOOL_RESULT_RETURNED",
                {
                    "step_num": step_num,
                    "llm_tool_call_id": tool_call.id,
                    "tool_name": "create_resource",
                    "logical_operation_id": str(decision.logical_operation_id),
                    "outcome": "client_error",
                    "status_code": exc.status_code,
                },
            )
            return LLMFunctionResponse(
                tool_call_id=tool_call.id,
                name="create_resource",
                response={"status": "FAILED", "status_code": exc.status_code},
                provider_call_id=tool_call.provider_call_id,
            )


class LLMAgentWorkload:
    """Gemini-powered tool-calling agent workload."""

    def __init__(self, *, llm_provider: LLMProvider | None = None) -> None:
        self._injected_provider = llm_provider

    def execute(
        self,
        *,
        db: Session,
        run: Run,
        adapter: SimulatorAdapter,
        event_journal: EventJournal,
        effect_journal: EffectJournal,
        workload_config: dict[str, Any],
        fault_config: dict[str, Any],
    ) -> None:
        provider = self._injected_provider or GeminiProvider()
        model = workload_config.get("model") or settings.llm_default_model
        raw_max_steps = workload_config.get("max_steps", 5)
        if isinstance(raw_max_steps, bool) or not isinstance(raw_max_steps, int):
            raise ValueError(f"max_steps must be an integer, got {raw_max_steps!r}")
        if raw_max_steps < 1 or raw_max_steps > 15:
            raise ValueError(f"max_steps must be between 1 and 15, got {raw_max_steps}")
        max_steps = raw_max_steps
        use_idempotency_key = bool(workload_config.get("use_idempotency_key", False))
        timeout_seconds = workload_config.get("llm_timeout_seconds")
        task_prompt = str(
            workload_config.get(
                "task_prompt", "Create one refund resource with amount 50."
            )
        )

        op_tracker = LogicalOperationTracker(
            db, run.id, use_idempotency_key=use_idempotency_key
        )
        dispatcher = ToolDispatcher(
            adapter=adapter,
            event_journal=event_journal,
            effect_journal=effect_journal,
            op_tracker=op_tracker,
            fault_config=fault_config,
        )

        messages: list[LLMMessage] = [LLMMessage(role="user", text=task_prompt)]

        try:
            for step_num in range(1, max_steps + 1):
                event_journal.record(
                    "AGENT_STEP_STARTED",
                    {
                        "step_num": step_num,
                        "provider": getattr(provider, "provider_name", "gemini"),
                        "model": model,
                    },
                )
                event_journal.record(
                    "LLM_REQUEST_SENT",
                    {
                        "step_num": step_num,
                        "provider": getattr(provider, "provider_name", "gemini"),
                        "model": model,
                        "message_count": len(messages),
                        "tool_names": [t.name for t in TOOL_DECLARATIONS],
                    },
                )

                try:
                    llm_resp = provider.generate(
                        messages=messages,
                        tools=TOOL_DECLARATIONS,
                        model=model,
                        timeout_seconds=timeout_seconds,
                    )
                except LLMProviderError as exc:
                    event_journal.record(
                        "AGENT_PROVIDER_ERROR",
                        {"step_num": step_num, "error": str(exc)[:512]},
                    )
                    raise

                event_journal.record(
                    "LLM_RESPONSE_RECEIVED",
                    {
                        "step_num": step_num,
                        "provider": llm_resp.provider,
                        "model": llm_resp.model,
                        "finish_reason": llm_resp.finish_reason,
                        "tool_call_count": len(llm_resp.tool_calls),
                        "has_text": llm_resp.text is not None,
                    },
                )

                messages.append(
                    LLMMessage(
                        role="model",
                        text=llm_resp.text,
                        tool_calls=llm_resp.tool_calls,
                        raw_content=llm_resp.raw_content,
                    )
                )

                if not llm_resp.tool_calls:
                    if not llm_resp.text or not llm_resp.text.strip():
                        event_journal.record(
                            "AGENT_EMPTY_RESPONSE",
                            {
                                "step_num": step_num,
                                "finish_reason": llm_resp.finish_reason,
                            },
                        )
                        raise LLMProviderError(
                            "LLM returned empty response without tool calls or text"
                        )
                    event_journal.record(
                        "AGENT_COMPLETED",
                        {
                            "step_num": step_num,
                            "final_text": llm_resp.text[:512],
                        },
                    )
                    return

                tool_responses: list[LLMFunctionResponse] = []
                for tc in llm_resp.tool_calls:
                    tool_responses.append(dispatcher.dispatch(step_num=step_num, tool_call=tc))

                messages.append(LLMMessage(role="tool", tool_responses=tool_responses))

            event_journal.record(
                "AGENT_MAX_STEPS_REACHED",
                {"max_steps": max_steps},
            )
        finally:
            if self._injected_provider is None and hasattr(provider, "close"):
                try:
                    provider.close()
                except Exception:
                    logging.getLogger(__name__).warning(
                        "Failed to close LLM provider cleanly", exc_info=True
                    )
