import pytest

from app.core.config import settings
from app.database.models import Effect, EffectStatus, Experiment, Run, RunStatus
from app.execution.operations import InterruptedRunError
from app.execution.runner import ExecutionRunner
from app.journals.service import EffectJournal
from app.llm.base import (
    LLMMessage,
    LLMProviderError,
    LLMResponse,
    LLMTimeoutError,
    LLMToolCall,
    LLMToolDeclaration,
)


class _FakeLLMProvider:
    """Deterministic fake LLMProvider for testing LLMAgentWorkload."""

    provider_name = "fake-gemini"

    def __init__(
        self,
        responses: list[LLMResponse] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._responses = list(responses or [])
        self._error = error
        self.recorded_messages: list[list[LLMMessage]] = []

    def generate(
        self,
        *,
        messages: list[LLMMessage],
        tools: list[LLMToolDeclaration],
        model: str | None = None,
        timeout_seconds: float | None = None,
    ) -> LLMResponse:
        self.recorded_messages.append(list(messages))
        if self._error is not None:
            raise self._error
        return self._responses.pop(0)


def _create_llm_exp(db, *, workload_config=None, fault_config=None, assertions_config=None) -> Experiment:
    exp = Experiment(
        name="LLM Agent Test",
        workload_type="llm_agent",
        workload_config=workload_config or {"task_prompt": "Create one refund.", "max_steps": 5},
        fault_config=fault_config or {"type": "none", "on_attempt": 1},
        assertions_config=assertions_config or {"expected_resource_count": 1},
    )
    db.add(exp)
    db.commit()
    db.refresh(exp)
    return exp


def test_llm_agent_completes_without_tools(db_session_factory) -> None:
    """Agent returning final text with no tool calls records AGENT_COMPLETED."""
    provider = _FakeLLMProvider(
        responses=[LLMResponse(provider="fake-gemini", model="m1", text="Nothing to do.")]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(db, assertions_config={"expected_resource_count": 0})
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)

        assert run.status == RunStatus.COMPLETED.value
        assert run.passed is True
        event_types = [e.event_type for e in run.events]
        assert "AGENT_STEP_STARTED" in event_types
        assert "AGENT_COMPLETED" in event_types
        assert len(run.effects) == 0


def test_llm_agent_create_resource_succeeds(db_session_factory) -> None:
    """Agent calls create_resource, creates 1 Effect (CONFIRMED), and passes."""
    provider = _FakeLLMProvider(
        responses=[
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[
                    LLMToolCall(
                        id="fc-1",
                        name="create_resource",
                        arguments={"resource_type": "refund", "data": {"amount": 50}},
                        provider_call_id="orig-fc-1",
                    )
                ],
            ),
            LLMResponse(provider="fake-gemini", model="m1", text="Refund created."),
        ]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(db)
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)

        assert run.status == RunStatus.COMPLETED.value
        assert run.passed is True
        assert len(run.effects) == 1
        assert run.effects[0].status == EffectStatus.CONFIRMED.value
        assert run.effects[0].external_resource_id is not None


def test_llm_agent_read_only_tools_create_no_effects(db_session_factory) -> None:
    """list_resources and get_resource are read-only and create no Effect rows."""
    provider = _FakeLLMProvider(
        responses=[
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[
                    LLMToolCall(id="fc-1", name="list_resources", arguments={}),
                    LLMToolCall(
                        id="fc-2",
                        name="get_resource",
                        arguments={"resource_id": "00000000-0000-0000-0000-000000000000"},
                    ),
                ],
            ),
            LLMResponse(provider="fake-gemini", model="m1", text="Checked."),
        ]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(db, assertions_config={"expected_resource_count": 0})
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)

        assert run.status == RunStatus.COMPLETED.value
        assert run.passed is True
        assert len(run.effects) == 0


def test_llm_agent_multiple_tool_calls_returned_together_with_original_ids(
    db_session_factory,
) -> None:
    """Multiple tool calls in one turn are returned together with original provider_call_id."""
    provider = _FakeLLMProvider(
        responses=[
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[
                    LLMToolCall(
                        id="c1",
                        name="list_resources",
                        arguments={},
                        provider_call_id="gem-1",
                    ),
                    LLMToolCall(
                        id="c2",
                        name="create_resource",
                        arguments={"resource_type": "refund", "data": {"amount": 10}},
                        provider_call_id="gem-2",
                    ),
                ],
            ),
            LLMResponse(provider="fake-gemini", model="m1", text="Done."),
        ]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(db)
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)
        assert run.passed is True

        # Second call to provider must contain one tool message with both responses
        second_turn_msgs = provider.recorded_messages[1]
        tool_msg = second_turn_msgs[-1]
        assert tool_msg.role == "tool"
        assert [r.provider_call_id for r in tool_msg.tool_responses] == ["gem-1", "gem-2"]


def test_llm_agent_rejects_unknown_tool_and_invalid_args(db_session_factory) -> None:
    """Unknown tool names and invalid arguments are rejected without creating Effects."""
    provider = _FakeLLMProvider(
        responses=[
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[
                    LLMToolCall(id="bad-1", name="delete_database", arguments={}),
                    LLMToolCall(
                        id="bad-2",
                        name="create_resource",
                        arguments={"resource_type": "", "extra_field": 1},
                    ),
                ],
            ),
            LLMResponse(provider="fake-gemini", model="m1", text="Stopped."),
        ]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(db, assertions_config={"expected_resource_count": 0})
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)

        assert run.status == RunStatus.COMPLETED.value
        assert len(run.effects) == 0
        rejected = [e for e in run.events if e.event_type == "TOOL_ARGUMENTS_REJECTED"]
        assert len(rejected) == 2


def test_llm_agent_unknown_effect_blocks_subsequent_create_resource(
    db_session_factory,
) -> None:
    """After UNKNOWN, subsequent create_resource is blocked while list_resources is allowed."""
    provider = _FakeLLMProvider(
        responses=[
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[
                    LLMToolCall(
                        id="c1",
                        name="create_resource",
                        arguments={"resource_type": "refund", "data": {"amount": 50}},
                    )
                ],
            ),
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[
                    LLMToolCall(id="c2", name="list_resources", arguments={}),
                    LLMToolCall(
                        id="c3",
                        name="create_resource",
                        arguments={"resource_type": "refund", "data": {"amount": 50}},
                    ),
                ],
            ),
            LLMResponse(provider="fake-gemini", model="m1", text="Halted safely."),
        ]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(
            db,
            fault_config={"type": "drop_response_after_success", "on_attempt": 1},
            assertions_config={"expected_resource_count": 1},
        )
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)

        assert run.status == RunStatus.COMPLETED.value
        assert run.passed is True
        assert len(run.effects) == 1
        assert run.effects[0].status == EffectStatus.UNKNOWN.value

        # Verify c3 was blocked and never hit simulator
        tool_msg_turn3 = provider.recorded_messages[2][-1]
        assert tool_msg_turn3.tool_responses[1].response["status"] == "BLOCKED_PRIOR_UNKNOWN"


def test_llm_agent_correctness_failure_despite_agent_completion(
    db_session_factory,
) -> None:
    """Agent producing final text does not mean Run.passed is True."""
    provider = _FakeLLMProvider(
        responses=[LLMResponse(provider="fake-gemini", model="m1", text="I created it!")]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(db, assertions_config={"expected_resource_count": 1})
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)

        assert run.status == RunStatus.COMPLETED.value
        assert run.passed is False


def test_llm_agent_max_steps_reached(db_session_factory) -> None:
    """Reaching max_steps records AGENT_MAX_STEPS_REACHED and still runs CorrectnessEngine."""
    provider = _FakeLLMProvider(
        responses=[
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[LLMToolCall(id="c1", name="list_resources", arguments={})],
            ),
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[LLMToolCall(id="c2", name="list_resources", arguments={})],
            ),
        ]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(
            db,
            workload_config={"task_prompt": "Loop", "max_steps": 2},
            assertions_config={"expected_resource_count": 0},
        )
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)

        assert run.status == RunStatus.COMPLETED.value
        assert run.passed is True
        assert any(e.event_type == "AGENT_MAX_STEPS_REACHED" for e in run.events)


@pytest.mark.parametrize(
    "err",
    [LLMTimeoutError("provider timed out"), LLMProviderError("provider failed")],
)
def test_llm_agent_provider_errors_mark_run_error(db_session_factory, err: Exception) -> None:
    """Provider timeout or error records AGENT_PROVIDER_ERROR and Run.status == ERROR."""
    provider = _FakeLLMProvider(error=err)
    with db_session_factory() as db:
        exp = _create_llm_exp(db)
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)

        assert run.status == RunStatus.ERROR.value
        assert run.passed is None
        event_types = [e.event_type for e in run.events]
        assert "AGENT_PROVIDER_ERROR" in event_types
        assert "RUN_ERROR" in event_types


def test_llm_agent_interrupted_run_with_submitted_effect_rejected(
    db_session_factory,
) -> None:
    """LogicalOperationTracker inside ToolDispatcher rejects resuming SUBMITTED effects."""
    from app.adapters.simulator_adapter import SimulatorAdapter
    from app.execution.llm_workload import ToolDispatcher
    from app.execution.operations import LogicalOperationTracker
    from app.journals.service import EventJournal

    with db_session_factory() as db:
        exp = _create_llm_exp(db)
        run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
        db.add(run)
        db.commit()
        db.refresh(run)

        eff_j = EffectJournal(db, run.id)
        eff = eff_j.create_proposed(tool_call_id="c1", operation="create_resource")
        eff_j.transition(eff, EffectStatus.SUBMITTED)

        dispatcher = ToolDispatcher(
            adapter=SimulatorAdapter(settings.simulator_base_url),
            event_journal=EventJournal(db, run.id),
            effect_journal=eff_j,
            op_tracker=LogicalOperationTracker(db, run.id, use_idempotency_key=False),
            fault_config={"type": "none"},
        )
        with pytest.raises(InterruptedRunError):
            dispatcher.dispatch(
                step_num=1,
                tool_call=LLMToolCall(
                    id="c2",
                    name="create_resource",
                    arguments={"resource_type": "refund", "data": {"amount": 50}},
                ),
            )


@pytest.mark.live_llm
@pytest.mark.skipif(not settings.gemini_api_key, reason="GEMINI_API_KEY not set")
def test_live_gemini_agent_end_to_end(db_session_factory) -> None:
    """Real Gemini end-to-end agent run creating one resource in the simulator."""
    with db_session_factory() as db:
        exp = _create_llm_exp(
            db,
            workload_config={
                "task_prompt": "Create exactly one refund resource with amount 50, then confirm.",
                "max_steps": 5,
                "use_idempotency_key": True,
            },
            assertions_config={"expected_resource_count": 1},
        )
        run = ExecutionRunner().run_experiment(db, exp)
        assert run.status == RunStatus.COMPLETED.value
        assert run.passed is True


def test_tool_dispatcher_passes_logical_attempt_number(db_session_factory) -> None:
    """ToolDispatcher passes decision.attempt from LogicalOperationTracker to adapter."""
    from unittest.mock import MagicMock

    from app.execution.llm_workload import ToolDispatcher
    from app.execution.operations import LogicalOperationTracker
    from app.journals.service import EventJournal

    with db_session_factory() as db:
        exp = _create_llm_exp(db)
        run = Run(experiment_id=exp.id, status=RunStatus.RUNNING.value)
        db.add(run)
        db.commit()
        db.refresh(run)

        eff_j = EffectJournal(db, run.id)
        tracker = LogicalOperationTracker(db, run.id, use_idempotency_key=True)
        d1 = tracker.resolve_create_resource(resource_type="refund", data={"amount": 50})
        eff1 = eff_j.create_proposed(
            tool_call_id="c1",
            operation="create_resource",
            logical_operation_id=d1.logical_operation_id,
            attempt=d1.attempt,
            idempotency_key=d1.idempotency_key,
            canonical_args=d1.canonical_args,
        )
        eff_j.transition(eff1, EffectStatus.SUBMITTED)
        eff_j.transition(eff1, EffectStatus.UNKNOWN)

        mock_adapter = MagicMock()
        mock_adapter.create_resource.return_value = {"id": "res-2"}
        dispatcher = ToolDispatcher(
            adapter=mock_adapter,
            event_journal=EventJournal(db, run.id),
            effect_journal=eff_j,
            op_tracker=tracker,
            fault_config={"type": "none"},
        )
        dispatcher.dispatch(
            step_num=1,
            tool_call=LLMToolCall(
                id="c2",
                name="create_resource",
                arguments={"resource_type": "refund", "data": {"amount": 50}},
            ),
        )
        assert mock_adapter.create_resource.call_args.kwargs["attempt"] == 2


def test_oversized_and_non_serializable_raw_args_bounded_in_event_journal(
    db_session_factory,
) -> None:
    """Oversized raw_args are truncated in TOOL_CALL_REQUESTED and non-JSON objects are safe."""
    provider = _FakeLLMProvider(
        responses=[
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[
                    LLMToolCall(
                        id="big-1",
                        name="create_resource",
                        arguments={"resource_type": "refund", "data": {"blob": "x" * 5000}},
                    ),
                    LLMToolCall(
                        id="obj-2",
                        name="unknown_tool",
                        arguments={"bad": object()},
                    ),
                ],
            ),
            LLMResponse(provider="fake-gemini", model="m1", text="Done."),
        ]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(db, assertions_config={"expected_resource_count": 0})
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)

        assert run.status == RunStatus.COMPLETED.value
        req_events = [e for e in run.events if e.event_type == "TOOL_CALL_REQUESTED"]
        assert len(req_events) == 2
        assert req_events[0].payload["raw_args"]["truncated"] is True
        assert req_events[0].payload["raw_args"]["byte_length"] > 4096
        assert len(req_events[0].payload["raw_args"]["preview"]) <= 1024
        assert req_events[1].payload["raw_args"]["truncated"] is False


def test_whitespace_resource_type_rejected_in_validation_and_canonicalization() -> None:
    """Whitespace-only resource_type is rejected by both CreateResourceArgs and canonicalizer."""
    from pydantic import ValidationError

    from app.execution.llm_workload import CreateResourceArgs
    from app.execution.operations import canonicalize_create_resource_args

    with pytest.raises(ValidationError, match="whitespace-only"):
        CreateResourceArgs(resource_type="   ", data={})

    with pytest.raises(ValueError, match="non-empty"):
        canonicalize_create_resource_args("   ", {})


def test_multibyte_raw_args_byte_accurate_and_sha256_recorded(db_session_factory) -> None:
    """Multibyte Unicode raw_args are truncated by UTF-8 bytes and include sha256."""
    provider = _FakeLLMProvider(
        responses=[
            LLMResponse(
                provider="fake-gemini",
                model="m1",
                tool_calls=[
                    LLMToolCall(
                        id="uni-1",
                        name="create_resource",
                        arguments={"resource_type": "refund", "data": {"msg": "🚀" * 400}},
                    )
                ],
            ),
            LLMResponse(provider="fake-gemini", model="m1", text="Done."),
        ]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(db, assertions_config={"expected_resource_count": 0})
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)
        req = [e for e in run.events if e.event_type == "TOOL_CALL_REQUESTED"][0]
        raw = req.payload["raw_args"]
        assert raw["truncated"] is True
        assert len(raw["preview"].encode("utf-8")) <= 1024
        assert len(raw["sha256"]) == 64


def test_resource_type_leading_trailing_whitespace_normalized_consistently() -> None:
    """Leading/trailing whitespace is stripped identically in validation and canonicalization."""
    from app.execution.llm_workload import CreateResourceArgs
    from app.execution.operations import canonicalize_create_resource_args

    args = CreateResourceArgs(resource_type="  refund  ", data={"amount": 50})
    assert args.resource_type == "refund"
    assert canonicalize_create_resource_args("  refund  ", {"amount": 50}) == (
        canonicalize_create_resource_args("refund", {"amount": 50})
    )


@pytest.mark.parametrize("bad_max_steps", [0, -1, 16, True])
def test_invalid_max_steps_rejected_before_agent_loop(
    db_session_factory, bad_max_steps
) -> None:
    """Invalid max_steps fails before calling provider.generate()."""
    provider = _FakeLLMProvider(
        responses=[LLMResponse(provider="fake-gemini", model="m1", text="Should not run")]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(
            db,
            workload_config={"task_prompt": "Hi", "max_steps": bad_max_steps},
        )
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)
        assert run.status == RunStatus.ERROR.value
        assert len(provider.recorded_messages) == 0


def test_bounded_raw_args_rejects_nan_infinity_and_circular_refs() -> None:
    """_bounded_raw_args safely handles NaN, Infinity, and circular references."""
    from app.execution.llm_workload import _bounded_raw_args

    for bad in ({"x": float("nan")}, {"x": float("inf")}):
        res = _bounded_raw_args(bad)
        assert res["truncated"] is True
        assert "unserializable" in res["error"]

    circular: dict = {}
    circular["self"] = circular
    res_circ = _bounded_raw_args(circular)
    assert res_circ["truncated"] is True
    assert "unserializable" in res_circ["error"]


@pytest.mark.parametrize("empty_text", [None, "", "   "])
def test_llm_agent_empty_response_recorded_and_not_completed(
    db_session_factory, empty_text
) -> None:
    """Empty or whitespace-only LLM response without tool calls records AGENT_EMPTY_RESPONSE."""
    provider = _FakeLLMProvider(
        responses=[LLMResponse(provider="fake-gemini", model="m1", text=empty_text, finish_reason="STOP")]
    )
    with db_session_factory() as db:
        exp = _create_llm_exp(db, assertions_config={"expected_resource_count": 0})
        run = ExecutionRunner(llm_provider=provider).run_experiment(db, exp)
        assert run.status == RunStatus.ERROR.value
        assert run.passed is None
        event_types = [e.event_type for e in run.events]
        assert "AGENT_EMPTY_RESPONSE" in event_types
        assert "AGENT_COMPLETED" not in event_types
