from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CreateApprovalRequest(BaseModel):
    """Request payload for creating an immutable operator decision."""

    model_config = ConfigDict(extra="forbid")

    logical_operation_id: uuid.UUID
    action: Literal["approve_retry", "approve_skip", "reject"]
    expected_request_hash: str | None = Field(
        default=None,
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    )
    target_logical_operation_id: uuid.UUID | None = None
    reason: str = Field(min_length=1, max_length=2000)
    expires_in_seconds: int = Field(default=3600, ge=1, le=86400 * 7)

    @model_validator(mode="after")
    def _validate_action_fields(self) -> "CreateApprovalRequest":
        if self.action == "approve_retry":
            if self.expected_request_hash is None:
                raise ValueError("expected_request_hash is required for approve_retry.")
        else:
            if self.expected_request_hash is not None:
                raise ValueError(f"expected_request_hash is not allowed for {self.action}.")
            if self.target_logical_operation_id is not None:
                raise ValueError(f"target_logical_operation_id is not allowed for {self.action}.")
        return self


class RevokeApprovalRequest(BaseModel):
    """Request payload for revoking an operator decision."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=2000)


class OperatorApprovalResponse(BaseModel):
    """Serialized immutable operator approval record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    effect_id: uuid.UUID
    logical_operation_id: uuid.UUID
    action: str
    expected_request_hash: str | None
    target_logical_operation_id: uuid.UUID | None
    actor_id: str
    actor_type: str
    reason: str
    expires_at: datetime
    created_at: datetime


class ApprovalRevocationResponse(BaseModel):
    """Serialized immutable approval revocation record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    approval_id: uuid.UUID
    actor_id: str
    reason: str
    created_at: datetime
