from types import SimpleNamespace

import httpx
import pytest
from google.genai import types

from app.adapters.simulator_adapter import SimulatorAdapter
from app.core.config import settings
from app.llm.base import (
    LLMFunctionResponse,
    LLMMessage,
    LLMProviderError,
    LLMTimeoutError,
    LLMToolDeclaration,
)
from app.llm.gemini_provider import GeminiProvider


class _FakeModels:
    def __init__(self, responses: list[object] | None = None, error: Exception | None = None):
        self._responses = list(responses or [])
        self._error = error
        self.calls: list[dict] = []

    def generate_content(self, *, model: str, contents: list, config: types.GenerateContentConfig):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self._error is not None:
            raise self._error
        return self._responses.pop(0)


class _FakeGenaiClient:
    def __init__(self, responses: list[object] | None = None, error: Exception | None = None):
        self.models = _FakeModels(responses=responses, error=error)


def _sample_tools() -> list[LLMToolDeclaration]:
    return [
        LLMToolDeclaration(
            name="create_resource",
            description="Create a resource in the external simulator.",
            parameters_schema={
                "type": "object",
                "properties": {
                    "resource_type": {"type": "string"},
                    "data": {"type": "object"},
                },
                "required": ["resource_type"],
            },
        )
    ]


def test_gemini_provider_disables_afc_and_normalizes_single_tool_call() -> None:
    """GeminiProvider disables automatic function calling and normalizes tool calls."""
    fc_part = types.Part.from_function_call(
        name="create_resource",
        args={"resource_type": "refund", "data": {"amount": 50}},
    )
    model_content = types.Content(role="model", parts=[fc_part])
    fake_resp = SimpleNamespace(
        candidates=[SimpleNamespace(content=model_content, finish_reason="STOP")]
    )
    fake_client = _FakeGenaiClient(responses=[fake_resp])
    provider = GeminiProvider(api_key="test-key", default_model="gemini-3.8-flash", client=fake_client)

    resp = provider.generate(
        messages=[LLMMessage(role="user", text="Create a refund of 50.")],
        tools=_sample_tools(),
    )

    assert resp.provider == "gemini"
    assert resp.model == "gemini-3.8-flash"
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].name == "create_resource"
    assert resp.tool_calls[0].arguments == {"resource_type": "refund", "data": {"amount": 50}}
    assert resp.raw_content is model_content

    sent_config = fake_client.models.calls[0]["config"]
    assert sent_config.automatic_function_calling.disable is True


def test_gemini_provider_normalizes_multiple_tool_calls_and_preserves_history() -> None:
    """Multiple tool calls and sequential function_response turns preserve Content structure."""
    fc1 = types.Part.from_function_call(name="list_resources", args={})
    fc2 = types.Part.from_function_call(name="create_resource", args={"resource_type": "refund"})
    turn1_content = types.Content(role="model", parts=[fc1, fc2])
    turn2_content = types.Content(role="model", parts=[types.Part.from_text(text="All done.")])

    fake_client = _FakeGenaiClient(
        responses=[
            SimpleNamespace(candidates=[SimpleNamespace(content=turn1_content, finish_reason="STOP")]),
            SimpleNamespace(candidates=[SimpleNamespace(content=turn2_content, finish_reason="STOP")]),
        ]
    )
    provider = GeminiProvider(api_key="test-key", client=fake_client)

    r1 = provider.generate(
        messages=[LLMMessage(role="user", text="Check and create.")],
        tools=_sample_tools(),
    )
    assert [tc.name for tc in r1.tool_calls] == ["list_resources", "create_resource"]

    r2 = provider.generate(
        messages=[
            LLMMessage(role="user", text="Check and create."),
            LLMMessage(role="model", tool_calls=r1.tool_calls, raw_content=r1.raw_content),
            LLMMessage(
                role="tool",
                tool_responses=[
                    LLMFunctionResponse(tool_call_id=r1.tool_calls[0].id, name="list_resources", response={"resources": []}),
                    LLMFunctionResponse(tool_call_id=r1.tool_calls[1].id, name="create_resource", response={"id": "123"}),
                ],
            ),
        ],
        tools=_sample_tools(),
    )
    assert r2.text == "All done."
    assert r2.tool_calls == []
    # Verify raw_content was preserved verbatim for turn 1
    assert fake_client.models.calls[1]["contents"][1] is turn1_content


def test_gemini_provider_timeout_and_missing_key_errors() -> None:
    """Timeouts raise LLMTimeoutError and missing API key raises LLMProviderError."""
    timeout_client = _FakeGenaiClient(error=httpx.ReadTimeout("timed out"))
    provider = GeminiProvider(api_key="test-key", default_timeout_seconds=1.0, client=timeout_client)
    with pytest.raises(LLMTimeoutError):
        provider.generate(messages=[LLMMessage(role="user", text="hi")], tools=[])

    no_key_provider = GeminiProvider(api_key="")
    with pytest.raises(LLMProviderError, match="GEMINI_API_KEY"):
        no_key_provider.generate(messages=[LLMMessage(role="user", text="hi")], tools=[])


def test_simulator_adapter_get_and_list_resources() -> None:
    """SimulatorAdapter.get_resource and list_resources read from live simulator HTTP."""
    import uuid

    adapter = SimulatorAdapter(settings.simulator_base_url, run_id=uuid.uuid4())
    try:
        adapter.reset_simulator()
        assert adapter.list_resources() == []
        assert adapter.get_resource("00000000-0000-0000-0000-000000000000") is None

        # Create one resource directly via HTTP to test read-only adapter methods
        created = adapter._client.post(
            "/resources",
            json={"resource_type": "refund", "data": {"amount": 25}},
            headers=adapter._run_headers(),
        ).json()

        listed = adapter.list_resources()
        assert len(listed) == 1
        assert listed[0]["id"] == created["id"]

        fetched = adapter.get_resource(created["id"])
        assert fetched is not None
        assert fetched["id"] == created["id"]
    finally:
        adapter.close()


@pytest.mark.live_llm
@pytest.mark.skipif(not settings.gemini_api_key, reason="GEMINI_API_KEY not set")
def test_live_gemini_function_calling_smoke() -> None:
    """Real Gemini API smoke test verifying native function calling."""
    provider = GeminiProvider()
    resp = provider.generate(
        messages=[
            LLMMessage(
                role="user",
                text="Call create_resource with resource_type='refund' and data={'amount': 50}.",
            )
        ],
        tools=_sample_tools(),
    )
    assert len(resp.tool_calls) >= 1
    assert resp.tool_calls[0].name == "create_resource"


@pytest.mark.parametrize("status_code", [401, 429, 500])
def test_gemini_provider_api_errors(status_code: int) -> None:
    """Gemini APIError for 401, 429, and 500 raises LLMProviderError."""
    from google.genai import errors as genai_errors

    api_err = genai_errors.APIError(
        code=status_code,
        response_json={"error": {"message": f"HTTP {status_code}"}},
    )
    client = _FakeGenaiClient(error=api_err)
    provider = GeminiProvider(api_key="test-key", client=client)
    with pytest.raises(LLMProviderError, match=str(status_code)):
        provider.generate(messages=[LLMMessage(role="user", text="hi")], tools=[])


def test_gemini_provider_empty_candidates_raises_error() -> None:
    """Empty candidates list raises LLMProviderError."""
    fake_resp = SimpleNamespace(candidates=[])
    client = _FakeGenaiClient(responses=[fake_resp])
    provider = GeminiProvider(api_key="test-key", client=client)
    with pytest.raises(LLMProviderError, match="no candidates"):
        provider.generate(messages=[LLMMessage(role="user", text="hi")], tools=[])


def test_gemini_provider_passes_original_id_only_when_present() -> None:
    """Part.from_function_response receives id= only when Gemini supplied fc.id."""
    provider = GeminiProvider(api_key="test-key")
    contents = provider._to_gemini_contents(
        [
            LLMMessage(
                role="tool",
                tool_responses=[
                    LLMFunctionResponse(
                        tool_call_id="orig-123",
                        name="create_resource",
                        response={"ok": True},
                        provider_call_id="orig-123",
                    ),
                    LLMFunctionResponse(
                        tool_call_id="gemini-fc-2",
                        name="list_resources",
                        response={"resources": []},
                        provider_call_id=None,
                    ),
                ],
            )
        ]
    )
    parts = contents[0].parts
    assert parts[0].function_response.id == "orig-123"
    assert parts[1].function_response.id is None


def test_gemini_provider_normal_text_response() -> None:
    """Normal STOP text response returns text with no tool calls."""
    content = types.Content(role="model", parts=[types.Part.from_text(text="Done.")])
    fake_resp = SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason="STOP")]
    )
    provider = GeminiProvider(
        api_key="test-key", client=_FakeGenaiClient(responses=[fake_resp])
    )
    resp = provider.generate(messages=[LLMMessage(role="user", text="hi")], tools=[])
    assert resp.text == "Done."
    assert resp.tool_calls == []
    assert resp.finish_reason == "STOP"


def test_gemini_provider_missing_function_call_id_sets_provider_call_id_none() -> None:
    """When Gemini omits fc.id, internal id is synthesized and provider_call_id is None."""
    fc_part = types.Part.from_function_call(name="list_resources", args={})
    content = types.Content(role="model", parts=[fc_part])
    fake_resp = SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason="STOP")]
    )
    provider = GeminiProvider(
        api_key="test-key", client=_FakeGenaiClient(responses=[fake_resp])
    )
    resp = provider.generate(messages=[LLMMessage(role="user", text="list")], tools=[])
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].id == "gemini-fc-1"
    assert resp.tool_calls[0].provider_call_id is None


@pytest.mark.parametrize("bad_reason", ["SAFETY", "MAX_TOKENS", "RECITATION", "OTHER"])
def test_gemini_provider_abnormal_finish_reason_raises_error(bad_reason: str) -> None:
    """Safety-blocked, max-token, and other abnormal finish reasons raise LLMProviderError."""
    content = types.Content(role="model", parts=[types.Part.from_text(text="Partial")])
    fake_resp = SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason=bad_reason)]
    )
    provider = GeminiProvider(
        api_key="test-key", client=_FakeGenaiClient(responses=[fake_resp])
    )
    with pytest.raises(LLMProviderError, match=bad_reason):
        provider.generate(messages=[LLMMessage(role="user", text="hi")], tools=[])


def test_gemini_provider_reuses_client_across_multiple_generate_calls(
    monkeypatch,
) -> None:
    """GeminiProvider constructs genai.Client once and reuses it across steps."""
    created_clients: list[_FakeGenaiClient] = []
    content = types.Content(role="model", parts=[types.Part.from_text(text="ok")])
    fake_resp = SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason="STOP")]
    )

    def _fake_client_ctor(**_kwargs):
        c = _FakeGenaiClient(responses=[fake_resp, fake_resp])
        c.close = lambda: None  # type: ignore[attr-defined]
        created_clients.append(c)
        return c

    monkeypatch.setattr("app.llm.gemini_provider.genai.Client", _fake_client_ctor)

    provider = GeminiProvider(api_key="test-key", default_timeout_seconds=10.0)
    provider.generate(messages=[LLMMessage(role="user", text="1")], tools=[])
    provider.generate(messages=[LLMMessage(role="user", text="2")], tools=[])
    assert len(created_clients) == 1
    provider.close()


def test_gemini_provider_rejects_none_finish_reason_and_handles_sdk_enums() -> None:
    """None finish_reason is rejected; SDK FinishReason.STOP passes; SAFETY/MAX_TOKENS fail."""
    content = types.Content(role="model", parts=[types.Part.from_text(text="ok")])

    none_resp = SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason=None)]
    )
    p_none = GeminiProvider(
        api_key="test-key", client=_FakeGenaiClient(responses=[none_resp])
    )
    with pytest.raises(LLMProviderError, match="finish_reason=None"):
        p_none.generate(messages=[LLMMessage(role="user", text="hi")], tools=[])

    stop_resp = SimpleNamespace(
        candidates=[
            SimpleNamespace(content=content, finish_reason=types.FinishReason.STOP)
        ]
    )
    p_stop = GeminiProvider(
        api_key="test-key", client=_FakeGenaiClient(responses=[stop_resp])
    )
    res = p_stop.generate(messages=[LLMMessage(role="user", text="hi")], tools=[])
    assert res.finish_reason == "STOP"

    for bad_enum in (types.FinishReason.SAFETY, types.FinishReason.MAX_TOKENS):
        bad_resp = SimpleNamespace(
            candidates=[SimpleNamespace(content=content, finish_reason=bad_enum)]
        )
        p_bad = GeminiProvider(
            api_key="test-key", client=_FakeGenaiClient(responses=[bad_resp])
        )
        with pytest.raises(LLMProviderError, match=bad_enum.name):
            p_bad.generate(messages=[LLMMessage(role="user", text="hi")], tools=[])


def test_gemini_provider_client_lifecycle_timeout_change_and_safe_close(
    monkeypatch,
) -> None:
    """Owned client recreates on timeout change, closes idempotently, and never closes injected."""
    created: list[SimpleNamespace] = []
    content = types.Content(role="model", parts=[types.Part.from_text(text="ok")])
    fake_resp = SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason="STOP")]
    )

    def _fake_ctor(**_kwargs):
        c = SimpleNamespace(
            models=_FakeModels(responses=[fake_resp, fake_resp]),
            closed_count=0,
        )
        def _close():
            c.closed_count += 1
        c.close = _close
        created.append(c)
        return c

    monkeypatch.setattr("app.llm.gemini_provider.genai.Client", _fake_ctor)

    provider = GeminiProvider(api_key="test-key", default_timeout_seconds=10.0)
    provider.generate(messages=[LLMMessage(role="user", text="1")], tools=[])
    provider.generate(
        messages=[LLMMessage(role="user", text="2")],
        tools=[],
        timeout_seconds=20.0,
    )
    assert len(created) == 2
    assert created[0].closed_count == 1
    provider.close()
    provider.close()
    assert created[1].closed_count == 1

    # Injected client is never closed by provider.close()
    injected = SimpleNamespace(
        models=_FakeModels(responses=[fake_resp]),
        closed_count=0,
    )
    injected.close = lambda: setattr(injected, "closed_count", injected.closed_count + 1)
    p_inj = GeminiProvider(api_key="test-key", client=injected)
    p_inj.close()
    assert injected.closed_count == 0

    # Cleanup error in close() must not mask primary exception
    broken_client = SimpleNamespace(
        models=_FakeModels(error=httpx.ReadTimeout("primary timeout")),
        close=lambda: (_ for _ in ()).throw(RuntimeError("close failed")),
    )
    p_broken = GeminiProvider(api_key="test-key", default_timeout_seconds=10.0)
    p_broken._client = broken_client
    p_broken._client_timeout = 10.0
    p_broken.close()  # should not raise


def test_gemini_provider_timeout_change_with_close_failure_creates_new_client(
    monkeypatch,
) -> None:
    """If closing the old client fails on timeout change, a new client is still created."""
    created: list[SimpleNamespace] = []
    content = types.Content(role="model", parts=[types.Part.from_text(text="ok")])
    fake_resp = SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason="STOP")]
    )

    def _fake_ctor(**_kwargs):
        c = SimpleNamespace(models=_FakeModels(responses=[fake_resp]))
        if len(created) == 0:
            c.close = lambda: (_ for _ in ()).throw(RuntimeError("close boom"))
        else:
            c.close = lambda: None
        created.append(c)
        return c

    monkeypatch.setattr("app.llm.gemini_provider.genai.Client", _fake_ctor)

    provider = GeminiProvider(api_key="test-key", default_timeout_seconds=10.0)
    provider.generate(messages=[LLMMessage(role="user", text="1")], tools=[])
    provider.generate(
        messages=[LLMMessage(role="user", text="2")],
        tools=[],
        timeout_seconds=25.0,
    )
    assert len(created) == 2
    assert provider._client is created[1]
    provider.close()
