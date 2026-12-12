from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class WorkloadConfigSchema(BaseModel):
    """Configuration for the deterministic scripted_create_resource workload."""

    retry_limit: int = Field(default=1, ge=0, le=10)
    use_idempotency_key: bool = False
    resource_type: str = Field(default="refund", min_length=1, max_length=128)
    resource_data: dict[str, Any] = Field(default_factory=lambda: {"amount": 50})


class LLMAgentConfigSchema(BaseModel):
    """Configuration for the Gemini-powered llm_agent workload."""

    task_prompt: str = Field(
        default="Create one refund resource with amount 50.",
        min_length=1,
        max_length=2000,
    )
    provider: Literal["gemini"] = "gemini"
    model: str | None = Field(default=None, min_length=1, max_length=128)
    max_steps: int = Field(default=5, ge=1, le=15)
    use_idempotency_key: bool = False
    llm_timeout_seconds: float | None = Field(default=None, gt=0.0, le=60.0)


class FaultConfigSchema(BaseModel):
    """Configuration for post-commit response suppression fault injection."""

    type: Literal["none", "drop_response_after_success"] = "none"
    on_attempt: int = Field(default=1, ge=1, le=10)


class AssertionsConfigSchema(BaseModel):
    """Expected external-state invariants."""

    expected_resource_count: int = Field(default=1, ge=0)


class CreateExperimentRequest(BaseModel):
    """Request payload for creating a FORGE experiment."""

    name: str = Field(min_length=1, max_length=255)
    workload_type: Literal["scripted_create_resource", "llm_agent"] = (
        "scripted_create_resource"
    )
    workload_config: dict[str, Any] = Field(default_factory=dict)
    fault_config: FaultConfigSchema = Field(default_factory=FaultConfigSchema)
    assertions_config: AssertionsConfigSchema = Field(
        default_factory=AssertionsConfigSchema
    )

    @model_validator(mode="after")
    def _validate_workload_config(self) -> "CreateExperimentRequest":
        if self.workload_type == "scripted_create_resource":
            validated = WorkloadConfigSchema.model_validate(self.workload_config)
        else:
            validated = LLMAgentConfigSchema.model_validate(self.workload_config)
        self.workload_config = validated.model_dump()
        return self


class ExperimentResponse(BaseModel):
    """Serialized Experiment record."""

    id: UUID
    name: str
    workload_type: str
    workload_config: dict[str, Any]
    fault_config: dict[str, Any]
    assertions_config: dict[str, Any]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class EffectReconciliationResponse(BaseModel):
    """Serialized append-only reconciliation record."""

    id: UUID
    effect_id: UUID
    run_id: UUID
    attempt_num: int
    logical_operation_id: UUID
    original_effect_status: str
    classification: str
    reason: str
    decision_rule_version: str
    inspector_used: str
    inspector_version: str
    observed_resource_id: UUID | None
    resource_exists: bool | None
    observed_fence_generation: int | None
    snapshot_complete: bool
    evidence_observed: dict[str, Any]
    inspected_at: datetime
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ReconciliationListResponse(BaseModel):
    """Paginated list of reconciliation records for a Run."""

    items: list[EffectReconciliationResponse]
    total: int
    limit: int
    offset: int


class SimulatorStateResponse(BaseModel):
    """Read-only run-scoped simulator state inspection response."""

    run_id: UUID
    resources: list[dict[str, Any]]
    idempotency_records: list[dict[str, Any]]
    max_fence_generation: int | None = None
    snapshot_id: UUID | None = None
    snapshot_complete: bool = True


class ExperimentListItemResponse(ExperimentResponse):
    """Experiment summary with aggregated run count and latest run status."""

    run_count: int
    latest_run_status: str | None


class ExperimentListResponse(BaseModel):
    """Paginated list of experiments."""

    items: list[ExperimentListItemResponse]
    total: int
    limit: int
    offset: int


class RunResponse(BaseModel):
    """Serialized Run record."""

    id: UUID
    experiment_id: UUID
    status: str
    passed: bool | None
    error_message: str | None
    started_at: datetime
    finished_at: datetime | None
    worker_id: UUID | None = None
    lease_generation: int | None = None
    heartbeat_at: datetime | None = None
    lease_expires_at: datetime | None = None
    worker_id: UUID | None = None
    heartbeat_at: datetime | None = None
    lease_expires_at: datetime | None = None
    lease_generation: int = 0

    model_config = ConfigDict(from_attributes=True)


class RunListResponse(BaseModel):
    """Paginated list of runs with global pass/fail counts."""

    items: list[RunResponse]
    total: int
    passed_count: int
    failed_count: int
    limit: int
    offset: int


class EventResponse(BaseModel):
    """Serialized Event Journal record."""

    id: UUID
    run_id: UUID
    sequence_num: int
    event_type: str
    payload: dict[str, Any]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class EffectReconciliationResponse(BaseModel):
    """Serialized append-only reconciliation record."""

    id: UUID
    effect_id: UUID
    run_id: UUID
    attempt_num: int
    logical_operation_id: UUID
    original_effect_status: str
    classification: str
    reason: str
    decision_rule_version: str
    inspector_used: str
    inspector_version: str
    observed_resource_id: UUID | None
    resource_exists: bool | None
    observed_fence_generation: int | None
    snapshot_complete: bool
    evidence_observed: dict[str, Any]
    inspected_at: datetime
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ReconciliationListResponse(BaseModel):
    """Paginated list of reconciliation records for a Run."""

    items: list[EffectReconciliationResponse]
    total: int
    limit: int
    offset: int


class SimulatorStateResponse(BaseModel):
    """Read-only run-scoped simulator state inspection response."""

    run_id: UUID
    resources: list[dict[str, Any]]
    idempotency_records: list[dict[str, Any]]
    max_fence_generation: int | None = None
    snapshot_id: UUID | None = None
    snapshot_complete: bool = True


class EffectResponse(BaseModel):
    """Serialized Effect Journal record."""

    id: UUID
    run_id: UUID
    logical_operation_id: UUID
    attempt: int
    tool_call_id: str
    operation: str
    idempotency_key: str | None
    request_hash: str | None = None
    external_resource_id: str | None
    status: str
    evidence: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AssertionResultResponse(BaseModel):
    """Serialized Correctness Engine assertion result."""

    id: UUID
    run_id: UUID
    assertion_name: str
    passed: bool
    expected: dict[str, Any]
    actual: dict[str, Any]
    evidence: dict[str, Any]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class EffectReconciliationResponse(BaseModel):
    """Serialized append-only reconciliation record."""

    id: UUID
    effect_id: UUID
    run_id: UUID
    attempt_num: int
    logical_operation_id: UUID
    original_effect_status: str
    classification: str
    reason: str
    decision_rule_version: str
    inspector_used: str
    inspector_version: str
    observed_resource_id: UUID | None
    resource_exists: bool | None
    observed_fence_generation: int | None
    snapshot_complete: bool
    evidence_observed: dict[str, Any]
    inspected_at: datetime
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ReconciliationListResponse(BaseModel):
    """Paginated list of reconciliation records for a Run."""

    items: list[EffectReconciliationResponse]
    total: int
    limit: int
    offset: int


class SimulatorStateResponse(BaseModel):
    """Read-only run-scoped simulator state inspection response."""

    run_id: UUID
    resources: list[dict[str, Any]]
    idempotency_records: list[dict[str, Any]]
    max_fence_generation: int | None = None
    snapshot_id: UUID | None = None
    snapshot_complete: bool = True
