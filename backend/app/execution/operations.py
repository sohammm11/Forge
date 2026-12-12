import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import Effect, EffectStatus


class AmbiguousLogicalOperationError(ValueError):
    """Raised when multiple unresolved UNKNOWN operations match the same arguments."""


class InterruptedRunError(RuntimeError):
    """Raised when attempting to resume a run that has in-flight SUBMITTED effects.

    Alpha limitation: interrupted RUNNING executions cannot be resumed
    automatically without a defined recovery policy.
    """


def canonicalize_create_resource_args(
    resource_type: str, data: dict[str, Any]
) -> str:
    """Validate and serialize create_resource arguments canonically.

    Canonicalization contract:
    - Dictionary keys are sorted recursively.
    - JSON formatting whitespace is minimized (separators=(",", ":")).
    - String values are preserved exactly.
    - NaN, Infinity, and -Infinity are rejected (allow_nan=False).
    - Numeric equivalence: JSON int (1) and float (1.0) remain distinct
      ("1" vs "1.0") because Python json.dumps preserves their types.
    """
    if not isinstance(resource_type, str):
        raise ValueError("resource_type must be a non-empty string")
    normalized_type = resource_type.strip()
    if not normalized_type:
        raise ValueError("resource_type must be a non-empty string")
    if not isinstance(data, dict):
        raise ValueError("data must be a JSON-compatible object (dict)")
    return json.dumps(
        {"resource_type": normalized_type, "data": data},
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


@dataclass(frozen=True)
class LogicalOperationDecision:
    """Resolved logical operation identity, attempt number, and idempotency key."""

    logical_operation_id: uuid.UUID
    attempt: int
    idempotency_key: str | None
    is_retry: bool
    canonical_args: str


class LogicalOperationTracker:
    """DB-backed Alpha policy for associating create_resource calls with logical operations.

    Queries persisted Effect rows in PostgreSQL so a newly constructed tracker
    recovers unresolved UNKNOWN operations within the same run.
    Note: Matching arguments do not prove matching user intent.
    """

    def __init__(
        self,
        db: Session,
        run_id: uuid.UUID,
        *,
        use_idempotency_key: bool,
    ) -> None:
        self._db = db
        self._run_id = run_id
        self._use_idempotency_key = use_idempotency_key

    def _make_idempotency_key(self, logical_operation_id: uuid.UUID) -> str | None:
        if not self._use_idempotency_key:
            return None
        return f"forge-op-{logical_operation_id}"

    def resolve_create_resource(
        self,
        *,
        resource_type: str,
        data: dict[str, Any],
    ) -> LogicalOperationDecision:
        """Resolve whether a create_resource call retries an UNKNOWN op or starts a new one."""
        canonical = canonicalize_create_resource_args(resource_type, data)

        effects = self._db.scalars(
            select(Effect)
            .where(
                Effect.run_id == self._run_id,
                Effect.operation == "create_resource",
            )
            .order_by(Effect.created_at.asc(), Effect.attempt.asc())
        ).all()

        if any(eff.status == EffectStatus.SUBMITTED.value for eff in effects):
            raise InterruptedRunError(
                "Cannot resume interrupted run with in-flight SUBMITTED effects; "
                "automatic recovery is unsupported in Alpha."
            )

        latest_by_op: dict[uuid.UUID, Effect] = {}
        for eff in effects:
            latest_by_op[eff.logical_operation_id] = eff

        matching_unknown: list[Effect] = [
            eff
            for eff in latest_by_op.values()
            if eff.status == EffectStatus.UNKNOWN.value
            and (eff.evidence or {}).get("canonical_args") == canonical
        ]

        if len(matching_unknown) > 1:
            op_ids = [str(e.logical_operation_id) for e in matching_unknown]
            raise AmbiguousLogicalOperationError(
                f"Multiple unresolved UNKNOWN operations match arguments: {op_ids}"
            )

        if len(matching_unknown) == 1:
            matched = matching_unknown[0]
            return LogicalOperationDecision(
                logical_operation_id=matched.logical_operation_id,
                attempt=matched.attempt + 1,
                idempotency_key=self._make_idempotency_key(matched.logical_operation_id),
                is_retry=True,
                canonical_args=canonical,
            )

        new_op_id = uuid.uuid4()
        return LogicalOperationDecision(
            logical_operation_id=new_op_id,
            attempt=1,
            idempotency_key=self._make_idempotency_key(new_op_id),
            is_retry=False,
            canonical_args=canonical,
        )
