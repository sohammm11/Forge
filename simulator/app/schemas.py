from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CreateResourceRequest(BaseModel):
    """Request body for creating a simulated external resource."""

    resource_type: str = Field(min_length=1, max_length=128)
    data: dict[str, Any] = Field(default_factory=dict)


class ResourceResponse(BaseModel):
    """Serialized representation of a simulated external resource."""

    id: UUID
    run_id: UUID
    resource_type: str
    data: dict[str, Any]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class IdempotencyRecordSnapshot(BaseModel):
    """Snapshot of a single SimIdempotencyRecord for reconciliation."""

    idempotency_key: str
    request_hash: str
    resource_id: UUID
    resource_exists: bool
    resource_run_id: UUID | None


class IdempotencyLookupResponse(IdempotencyRecordSnapshot):
    """Direct lookup response for GET /admin/idempotency/{key}."""

    run_id: UUID
    max_fence_generation: int | None


class ExternalStateResponse(BaseModel):
    """Ground-truth external state snapshot for FORGE verification."""

    run_id: UUID | None = None
    resource_count: int
    idempotency_record_count: int
    max_fence_generation: int | None = None
    total_records: int = 0
    has_more: bool = False
    next_offset: int | None = None
    resources: list[ResourceResponse]
    idempotency_records: list[IdempotencyRecordSnapshot] = Field(default_factory=list)


class ResetResponse(BaseModel):
    """Result of resetting the simulator state between experiments."""

    deleted_resources: int
    deleted_idempotency_records: int
