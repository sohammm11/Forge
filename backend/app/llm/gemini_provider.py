import logging
from typing import Any

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.core.config import settings
from app.llm.base import (
    LLMMessage,
    LLMProviderError,
    LLMResponse,
    LLMTimeoutError,
    LLMToolCall,
    LLMToolDeclaration,
)


class GeminiProvider:
    """Google Gemini implementation of LLMProvider using the google-genai SDK.

    Automatic function calling is explicitly disabled so FORGE retains full
    control over validation, side-effect journaling, fault injection, and retries.
    """

    provider_name = "gemini"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        default_model: str | None = None,
        default_timeout_seconds: float | None = None,
        client: Any | None = None,
    ) -> None:
        self._api_key = api_key if api_key is not None else settings.gemini_api_key
        self._default_model = default_model or settings.llm_default_model
        self._default_timeout = (
            default_timeout_seconds
            if default_timeout_seconds is not None
            else settings.llm_timeout_seconds
        )
        self._injected_client = client
        self._client: Any | None = None
        self._client_timeout: float | None = None

    def _get_client(self, timeout_seconds: float) -> Any:
        if self._injected_client is not None:
            return self._injected_client
        if not self._api_key:
            raise LLMProviderError(
                "GEMINI_API_KEY is not configured; cannot call GeminiProvider."
            )
        if self._client is None or self._client_timeout != timeout_seconds:
            self.close()
            timeout_ms = max(1, int(timeout_seconds * 1000))
            self._client = genai.Client(
                api_key=self._api_key,
                http_options=types.HttpOptions(timeout=timeout_ms),
            )
            self._client_timeout = timeout_seconds
        return self._client

    def close(self) -> None:
        """Close the lazily initialized Gemini client if owned by this provider."""
        if self._client is not None and hasattr(self._client, "close"):
            try:
                self._client.close()
            except Exception:
                logging.getLogger(__name__).warning(
                    "Failed to close Gemini client cleanly", exc_info=True
                )
        self._client = None
        self._client_timeout = None

    def _to_gemini_tools(
        self, tools: list[LLMToolDeclaration]
    ) -> list[types.Tool] | None:
        if not tools:
            return None
        declarations = [
            types.FunctionDeclaration(
                name=t.name,
                description=t.description,
                parameters=t.parameters_schema,
            )
            for t in tools
        ]
        return [types.Tool(function_declarations=declarations)]

    def _to_gemini_contents(self, messages: list[LLMMessage]) -> list[types.Content]:
        contents: list[types.Content] = []
        for msg in messages:
            if msg.raw_content is not None:
                contents.append(msg.raw_content)
                continue

            if msg.role == "tool":
                tool_parts = [
                    types.Part.from_function_response(
                        name=tr.name,
                        response=tr.response,
                        id=tr.provider_call_id,
                    )
                    for tr in msg.tool_responses
                ]
                contents.append(types.Content(role="user", parts=tool_parts))
                continue

            role = "model" if msg.role == "model" else "user"
            msg_parts: list[types.Part] = []
            if msg.text is not None:
                msg_parts.append(types.Part.from_text(text=msg.text))
            for tc in msg.tool_calls:
                msg_parts.append(
                    types.Part.from_function_call(name=tc.name, args=tc.arguments)
                )
            contents.append(types.Content(role=role, parts=msg_parts))
        return contents

    def generate(
        self,
        *,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
        model: str | None = None,
        timeout_seconds: float | None = None,
    ) -> LLMResponse:
        """Send a single generation turn to Gemini and normalize the response."""
        target_model = model or self._default_model
        timeout = (
            timeout_seconds if timeout_seconds is not None else self._default_timeout
        )
        client = self._get_client(timeout)
        gemini_tools = self._to_gemini_tools(tools)
        contents = self._to_gemini_contents(messages)

        config = types.GenerateContentConfig(
            tools=gemini_tools,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=True
            ),
        )

        try:
            raw_resp = client.models.generate_content(
                model=target_model,
                contents=contents,
                config=config,
            )
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise LLMTimeoutError(
                f"Gemini request timed out after {timeout}s"
            ) from exc
        except genai_errors.APIError as exc:
            raise LLMProviderError(
                f"Gemini API error (code={getattr(exc, 'code', 'unknown')}): {exc}"
            ) from exc
        except Exception as exc:
            raise LLMProviderError(f"Gemini provider request failed: {exc}") from exc

        candidates = getattr(raw_resp, "candidates", None) or []
        if not candidates:
            raise LLMProviderError("Gemini returned no candidates")

        candidate = candidates[0]
        raw_content = getattr(candidate, "content", None)
        parts = getattr(raw_content, "parts", None) or []

        text_chunks: list[str] = []
        tool_calls: list[LLMToolCall] = []
        for idx, part in enumerate(parts, start=1):
            part_text = getattr(part, "text", None)
            if part_text:
                text_chunks.append(part_text)
            fc = getattr(part, "function_call", None)
            if fc is not None:
                raw_fc_id = getattr(fc, "id", None)
                fc_id = str(raw_fc_id) if raw_fc_id else f"gemini-fc-{idx}"
                tool_calls.append(
                    LLMToolCall(
                        id=fc_id,
                        name=str(fc.name),
                        arguments=dict(fc.args or {}),
                        provider_call_id=str(raw_fc_id) if raw_fc_id else None,
                    )
                )

        finish_reason = getattr(candidate, "finish_reason", None)
        finish_reason_str = (
            getattr(finish_reason, "name", None) or str(finish_reason)
            if finish_reason is not None
            else None
        )
        if finish_reason_str not in {"STOP", "FinishReason.STOP"}:
            raise LLMProviderError(
                f"Gemini terminated abnormally with finish_reason={finish_reason_str!r}"
            )

        return LLMResponse(
            provider=self.provider_name,
            model=target_model,
            text="\n".join(text_chunks) if text_chunks else None,
            tool_calls=tool_calls,
            finish_reason=finish_reason_str,
            raw_content=raw_content,
        )
