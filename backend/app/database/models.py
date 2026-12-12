import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event as sa_event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates
from sqlalchemy import inspect as sa_inspect

from app.database.session import Base


class RunStatus(StrEnum):
    """Valid lifecycle states for a Run."""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    ERROR = "ERROR"


class EffectStatus(StrEnum):
    """Valid lifecycle states for an external Effect."""

    PROPOSED = "PROPOSED"
    SUBMITTED = "SUBMITTED"
    UNKNOWN = "UNKNOWN"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"


VALID_EFFECT_TRANSITIONS: dict[EffectStatus, set[EffectStatus]] = {
    EffectStatus.PROPOSED: {EffectStatus.SUBMITTED},
    EffectStatus.SUBMITTED: {
        EffectStatus.CONFIRMED,
        EffectStatus.FAILED,
        EffectStatus.UNKNOWN,
    },
    EffectStatus.CONFIRMED: set(),
    EffectStatus.FAILED: set(),
    EffectStatus.UNKNOWN: set(),
}


class InvalidEffectTransitionError(ValueError):
    """Raised when an Effect attempts an invalid state transition or initial state."""


class ImmutableEventError(RuntimeError):
    """Raised when application code attempts to update or delete an Event."""


class ImmutableEffectIdentityError(ValueError):
    """Raised when attempting to mutate logical_operation_id or attempt on an Effect."""


class Experiment(Base):
    """Reusable experiment configuration."""

    __tablename__ = "experiments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    workload_type: Mapped[str] = mapped_column(String(64), nullable=False)
    workload_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    fault_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    assertions_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    runs: Mapped[list["Run"]] = relationship(back_populates="experiment")


class Run(Base):
    """Single execution of an Experiment."""

    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'ERROR')",
            name="ck_runs_status",
        ),
        CheckConstraint(
            "lease_generation >= 0",
            name="ck_runs_lease_generation_non_negative",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    experiment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("experiments.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=RunStatus.PENDING.value
    )
    passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    worker_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    lease_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    reconciling_worker_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    reconciling_token: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    reconciling_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    experiment: Mapped["Experiment"] = relationship(back_populates="runs")
    events: Mapped[list["Event"]] = relationship(
        back_populates="run",
        order_by="Event.sequence_num",
    )
    effects: Mapped[list["Effect"]] = relationship(back_populates="run")
    assertion_results: Mapped[list["AssertionResult"]] = relationship(
        back_populates="run"
    )


class Event(Base):
    """Append-only execution history (what FORGE observed)."""

    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence_num", name="uq_events_run_sequence"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    sequence_num: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    run: Mapped["Run"] = relationship(back_populates="events")


@sa_event.listens_for(Event, "before_update")
def _prevent_event_update(_mapper: Any, _connection: Any, _target: Event) -> None:
    """Reject ORM updates to recorded Event rows."""
    raise ImmutableEventError("Events are append-only and cannot be updated.")


@sa_event.listens_for(Event, "before_delete")
def _prevent_event_delete(_mapper: Any, _connection: Any, _target: Event) -> None:
    """Reject ORM deletions of recorded Event rows."""
    raise ImmutableEventError("Events are append-only and cannot be deleted.")


class Effect(Base):
    """Tracks operations that may have mutated the external system."""

    __tablename__ = "effects"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PROPOSED', 'SUBMITTED', 'UNKNOWN', 'CONFIRMED', 'FAILED')",
            name="ck_effects_status",
        ),
        CheckConstraint("attempt >= 1", name="ck_effects_attempt_positive"),
        UniqueConstraint(
            "run_id",
            "logical_operation_id",
            "attempt",
            name="uq_effects_run_op_attempt",
        ),
        UniqueConstraint(
            "id",
            "run_id",
            "logical_operation_id",
            name="uq_effects_id_run_op",
        ),
        Index("ix_effects_run_id_logical_op", "run_id", "logical_operation_id"),
        Index("ix_effects_run_id_idempotency_key", "run_id", "idempotency_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    logical_operation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, default=uuid.uuid4
    )
    attempt: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    tool_call_id: Mapped[str] = mapped_column(String(128), nullable=False)
    operation: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    submitted_by_worker_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    submitted_lease_generation: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    external_resource_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=EffectStatus.PROPOSED.value
    )
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    run: Mapped["Run"] = relationship(back_populates="effects")

    def __init__(self, **kwargs: Any) -> None:
        initial_status = kwargs.get("status", EffectStatus.PROPOSED.value)
        if initial_status != EffectStatus.PROPOSED.value:
            raise InvalidEffectTransitionError(
                f"New Effect must start in {EffectStatus.PROPOSED.value!r}, got {initial_status!r}"
            )
        kwargs["status"] = EffectStatus.PROPOSED.value
        kwargs.setdefault("evidence", {})
        super().__init__(**kwargs)

    @validates("logical_operation_id", "attempt")
    def _validate_immutable_identity(self, key: str, value: Any) -> Any:
        """Prevent mutating logical_operation_id or attempt after Effect persistence."""
        if key == "attempt" and (not isinstance(value, int) or value < 1):
            raise ValueError(f"Effect attempt must be >= 1, got {value!r}")
        if sa_inspect(self).has_identity:
            current = getattr(self, key)
            if current is not None and value != current:
                raise ImmutableEffectIdentityError(
                    f"Effect.{key} is immutable after creation"
                )
        return value

    @validates("status")
    def _validate_status_transition(self, _key: str, new_status: str) -> str:
        """Enforce valid EffectStatus values and state transitions."""
        try:
            target = EffectStatus(new_status)
        except ValueError as exc:
            raise InvalidEffectTransitionError(
                f"Invalid effect status: {new_status!r}"
            ) from exc

        current_raw = self.status
        if current_raw is not None:
            current = EffectStatus(current_raw)
            if target != current and target not in VALID_EFFECT_TRANSITIONS[current]:
                raise InvalidEffectTransitionError(
                    f"Invalid effect transition: {current.value} -> {target.value}"
                )
        return target.value

    def transition_to(
        self,
        new_status: EffectStatus,
        *,
        external_resource_id: str | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> None:
        """Transition this effect to a new status with optional metadata."""
        self.status = new_status.value
        if external_resource_id is not None:
            self.external_resource_id = external_resource_id
        if evidence is not None:
            self.evidence = {**(self.evidence or {}), **evidence}


class AssertionResult(Base):
    """Correctness evaluation persisted after inspecting external state."""

    __tablename__ = "assertion_results"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    assertion_name: Mapped[str] = mapped_column(String(128), nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    expected: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    actual: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    run: Mapped["Run"] = relationship(back_populates="assertion_results")


class ImmutableReconciliationError(RuntimeError):
    """Raised when application code attempts to update or delete an EffectReconciliation."""


class EffectReconciliation(Base):
    """Append-only reconciliation evidence record for an Effect."""

    __tablename__ = "effect_reconciliations"
    __table_args__ = (
        CheckConstraint("attempt_num >= 1", name="ck_effect_reconciliations_attempt_positive"),
        CheckConstraint(
            "classification IN ('confirmed_applied', 'confirmed_not_applied', 'ambiguous', 'conflicting_evidence', 'unable_to_inspect')",
            name="ck_effect_reconciliations_classification",
        ),
        UniqueConstraint("effect_id", "attempt_num", name="uq_effect_reconciliations_effect_attempt"),
        Index("ix_effect_reconciliations_run_effect", "run_id", "effect_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    effect_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("effects.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    attempt_num: Mapped[int] = mapped_column(Integer, nullable=False)
    reconciling_token: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    reconciliation_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    original_effect_status: Mapped[str] = mapped_column(String(32), nullable=False)
    logical_operation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    submitted_lease_generation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expected_request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    observed_request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    observed_resource_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    resource_exists: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    observed_fence_generation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    snapshot_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    inspector_used: Mapped[str] = mapped_column(String(64), nullable=False)
    inspector_version: Mapped[str] = mapped_column(String(32), nullable=False)
    decision_rule_version: Mapped[str] = mapped_column(String(32), nullable=False)
    classification: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_observed: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    inspected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


@sa_event.listens_for(EffectReconciliation, "before_update")
def _reject_reconciliation_update(_mapper: Any, _connection: Any, _target: EffectReconciliation) -> None:
    raise ImmutableReconciliationError("EffectReconciliation records are append-only and cannot be updated.")


@sa_event.listens_for(EffectReconciliation, "before_delete")
def _reject_reconciliation_delete(_mapper: Any, _connection: Any, _target: EffectReconciliation) -> None:
    raise ImmutableReconciliationError("EffectReconciliation records are append-only and cannot be deleted.")


class OperatorApproval(Base):
    """Immutable operator decision record bound to a specific run, effect, and logical operation."""

    __tablename__ = "operator_approvals"
    __table_args__ = (
        CheckConstraint(
            "action IN ('approve_retry', 'approve_skip', 'reject')",
            name="ck_operator_approvals_action",
        ),
        CheckConstraint(
            "(action = 'approve_retry' AND expected_request_hash IS NOT NULL) "
            "OR (action IN ('approve_skip', 'reject'))",
            name="ck_operator_approvals_retry_hash",
        ),
        CheckConstraint(
            "actor_type = 'human_operator'",
            name="ck_operator_approvals_human_actor",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_operator_approvals_expires_after_created",
        ),
        CheckConstraint(
            "(action IN ('approve_skip', 'reject') AND expected_request_hash IS NULL "
            "AND target_logical_operation_id IS NULL) OR (action = 'approve_retry')",
            name="ck_operator_approvals_skip_reject_no_retry_fields",
        ),
        CheckConstraint(
            "expected_request_hash IS NULL OR expected_request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_operator_approvals_hash_hex",
        ),
        UniqueConstraint(
            "id",
            "run_id",
            "effect_id",
            name="uq_operator_approvals_id_run_effect",
        ),
        ForeignKeyConstraint(
            ["effect_id", "run_id", "logical_operation_id"],
            ["effects.id", "effects.run_id", "effects.logical_operation_id"],
            ondelete="RESTRICT",
            name="fk_operator_approvals_effect_run_op",
        ),
        Index("ix_operator_approvals_effect_created", "effect_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    effect_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    logical_operation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    expected_request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_logical_operation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="human_operator", server_default=text("'human_operator'")
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ApprovalSupersession(Base):
    """Immutable record marking an operator approval as superseded by a newer approval."""

    __tablename__ = "approval_supersessions"
    __table_args__ = (
        UniqueConstraint("approval_id", name="uq_approval_supersessions_approval_id"),
        CheckConstraint(
            "approval_id <> superseded_by_approval_id",
            name="ck_approval_supersessions_not_self",
        ),
        ForeignKeyConstraint(
            ["approval_id", "run_id", "effect_id"],
            ["operator_approvals.id", "operator_approvals.run_id", "operator_approvals.effect_id"],
            ondelete="RESTRICT",
            name="fk_approval_supersessions_approval_run_effect",
        ),
        ForeignKeyConstraint(
            ["superseded_by_approval_id", "run_id", "effect_id"],
            ["operator_approvals.id", "operator_approvals.run_id", "operator_approvals.effect_id"],
            ondelete="RESTRICT",
            name="fk_approval_supersessions_superseder_run_effect",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    effect_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    approval_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("operator_approvals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    superseded_by_approval_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("operator_approvals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ApprovalRevocation(Base):
    """Immutable record marking an operator approval as revoked."""

    __tablename__ = "approval_revocations"
    __table_args__ = (
        UniqueConstraint("approval_id", name="uq_approval_revocations_approval_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    approval_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("operator_approvals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
