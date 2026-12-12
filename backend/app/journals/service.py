import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import Effect, EffectStatus, Event, Run, RunStatus


class LeaseLostError(RuntimeError):
    """Raised when a worker loses ownership of an active run lease."""


def compute_create_resource_request_hash(
    resource_type: str,
    data: dict[str, Any] | None,
) -> str:
    """Compute canonical SHA-256 request hash matching simulator _hash_create_payload."""
    canonical = json.dumps(
        {"resource_type": resource_type.strip(), "data": data or {}},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _assert_lease_ownership(
    db: Session,
    run_id: uuid.UUID,
    expected_worker_id: uuid.UUID | None,
    expected_lease_generation: int | None,
) -> None:
    """Verify at the database boundary that this worker still owns an active lease."""
    if expected_worker_id is None or expected_lease_generation is None:
        return
    owner_ok = db.scalar(
        select(Run.id)
        .where(
            Run.id == run_id,
            Run.status == RunStatus.RUNNING.value,
            Run.worker_id == expected_worker_id,
            Run.lease_generation == expected_lease_generation,
            Run.lease_expires_at >= func.now(),
        )
        .with_for_update()
    )
    if owner_ok is None:
        db.rollback()
        raise LeaseLostError(
            f"Worker {expected_worker_id} (gen {expected_lease_generation}) "
            f"lost lease for run {run_id}."
        )


class EventJournal:
    """Incrementally records immutable Event rows for a single Run."""

    def __init__(
        self,
        db: Session,
        run_id: uuid.UUID,
        *,
        expected_worker_id: uuid.UUID | None = None,
        expected_lease_generation: int | None = None,
    ) -> None:
        self._db = db
        self._run_id = run_id
        self._expected_worker_id = expected_worker_id
        self._expected_lease_generation = expected_lease_generation
        current_max = db.scalar(
            select(func.max(Event.sequence_num)).where(Event.run_id == run_id)
        )
        self._next_seq = (current_max or 0) + 1

    def record(self, event_type: str, payload: dict[str, Any] | None = None) -> Event:
        """Append and immediately commit one Event row."""
        _assert_lease_ownership(
            self._db,
            self._run_id,
            self._expected_worker_id,
            self._expected_lease_generation,
        )
        event = Event(
            run_id=self._run_id,
            sequence_num=self._next_seq,
            event_type=event_type,
            payload=payload or {},
        )
        self._next_seq += 1
        self._db.add(event)
        self._db.commit()
        self._db.refresh(event)
        return event


class EffectJournal:
    """Incrementally records and transitions Effect rows via ORM state rules."""

    def __init__(
        self,
        db: Session,
        run_id: uuid.UUID,
        *,
        expected_worker_id: uuid.UUID | None = None,
        expected_lease_generation: int | None = None,
    ) -> None:
        self._db = db
        self._run_id = run_id
        self._expected_worker_id = expected_worker_id
        self._expected_lease_generation = expected_lease_generation

    def create_proposed(
        self,
        *,
        tool_call_id: str,
        operation: str,
        logical_operation_id: uuid.UUID | None = None,
        attempt: int = 1,
        idempotency_key: str | None = None,
        canonical_args: str | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> Effect:
        """Create and commit a new Effect starting in PROPOSED status."""
        _assert_lease_ownership(
            self._db,
            self._run_id,
            self._expected_worker_id,
            self._expected_lease_generation,
        )
        merged_evidence = dict(evidence or {})
        if canonical_args is not None:
            merged_evidence["canonical_args"] = canonical_args
        effect = Effect(
            run_id=self._run_id,
            logical_operation_id=logical_operation_id or uuid.uuid4(),
            attempt=attempt,
            tool_call_id=tool_call_id,
            operation=operation,
            idempotency_key=idempotency_key,
            evidence=merged_evidence,
        )
        self._db.add(effect)
        self._db.commit()
        self._db.refresh(effect)
        return effect

    def transition(
        self,
        effect: Effect,
        new_status: EffectStatus,
        *,
        external_resource_id: str | None = None,
        evidence: dict[str, Any] | None = None,
        submitted_by_worker_id: uuid.UUID | None = None,
        submitted_lease_generation: int | None = None,
        request_hash: str | None = None,
    ) -> Effect:
        """Transition an Effect using model validation and commit immediately."""
        _assert_lease_ownership(
            self._db,
            self._run_id,
            self._expected_worker_id,
            self._expected_lease_generation,
        )
        if new_status == EffectStatus.SUBMITTED:
            if submitted_by_worker_id is not None:
                effect.submitted_by_worker_id = submitted_by_worker_id
            if submitted_lease_generation is not None:
                effect.submitted_lease_generation = submitted_lease_generation
            if request_hash is not None:
                effect.request_hash = request_hash
        effect.transition_to(
            new_status,
            external_resource_id=external_resource_id,
            evidence=evidence,
        )
        self._db.commit()
        self._db.refresh(effect)
        return effect
