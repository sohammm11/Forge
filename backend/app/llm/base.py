from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field


class LLMProviderError(RuntimeError):
    """Raised when an LLM provider request fails."""


class LLMTimeoutError(LLMProviderError):
    """Raised when an LLM provider request times out."""


class LLMToolDeclaration(BaseModel):
    """Provider-agnostic declaration of a tool exposed to an LLM."""

    name: str
    description: str
    parameters_schema: dict[str, Any]


class LLMToolCall(BaseModel):
    """Normalized representation of a tool call requested by an LLM."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    provider_call_id: str | None = None


class LLMFunctionResponse(BaseModel):
    """Normalized tool execution result returned to an LLM."""

    tool_call_id: str
    name: str
    response: dict[str, Any]
    provider_call_id: str | None = None


class LLMMessage(BaseModel):
    """Normalized conversation turn, optionally carrying opaque provider state."""

    role: Literal["user", "model", "tool"]
    text: str | None = None
    tool_calls: list[LLMToolCall] = Field(default_factory=list)
    tool_responses: list[LLMFunctionResponse] = Field(default_factory=list)
    raw_content: Any | None = Field(default=None, exclude=True)


class LLMResponse(BaseModel):
    """Normalized response from an LLM provider."""

    provider: str
    model: str
    text: str | None = None
    tool_calls: list[LLMToolCall] = Field(default_factory=list)
    finish_reason: str | None = None
    raw_content: Any | None = Field(default=None, exclude=True)


class LLMProvider(Protocol):
    """Abstraction over LLM providers supporting native function/tool calling."""

    def generate(
        self,
        *,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
        model: str | None = None,
        timeout_seconds: float | None = None,
    ) -> LLMResponse: ...
