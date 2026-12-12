import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.models import (
    Effect,
    EffectReconciliation,
    EffectStatus,
    Event,
    Run,
    RunStatus,
)

INSPECTOR_USED = "simulator_admin_v1"
INSPECTOR_VERSION = "2.3.0"
DECISION_RULE_VERSION = "2.3.0"
DEFAULT_RECONCILE_LEASE_SECONDS = 30.0


class ReconciliationLeaseConflictError(RuntimeError):
    """Raised when a run cannot be claimed for reconciliation due to active ownership."""


class ReconciliationLeaseLostError(RuntimeError):
    """Raised when a reconciler loses its lease before TX 2 commits."""


@dataclass(frozen=True)
class ReconciliationLease:
    run_id: uuid.UUID
    worker_id: uuid.UUID
    token: uuid.UUID
    generation: int


@dataclass(frozen=True)
class EffectSnapshot:
    id: uuid.UUID
    status: str
    logical_operation_id: uuid.UUID
    attempt: int
    idempotency_key: str | None
    submitted_by_worker_id: uuid.UUID | None
    submitted_lease_generation: int | None
    request_hash: str | None
    evidence: dict[str, Any]
    has_http_submitted_event: bool


@dataclass(frozen=True)
class ClassificationResult:
    classification: str
    reason: str
    observed_request_hash: str | None = None
    observed_resource_id: uuid.UUID | None = None
    resource_exists: bool | None = None
    observed_fence_generation: int | None = None
    snapshot_complete: bool = False


def claim_reconciliation_lease(
    db: Session,
    run_id: uuid.UUID,
    worker_id: uuid.UUID,
    *,
    lease_seconds: float = DEFAULT_RECONCILE_LEASE_SECONDS,
) -> ReconciliationLease:
    """TX 1: Atomically claim reconciliation ownership and increment runs.lease_generation."""
    run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
    if run is None:
        db.rollback()
        raise LookupError(f"Run {run_id} not found")

    if run.status not in (RunStatus.ERROR.value, RunStatus.COMPLETED.value):
        db.rollback()
        raise ReconciliationLeaseConflictError(
            f"Run {run_id} has status {run.status}; must be ERROR or COMPLETED to reconcile."
        )

    active_exec = db.scalar(
        select(Run.id).where(
            Run.id == run_id,
            Run.worker_id.is_not(None),
            Run.lease_expires_at >= func.now(),
        )
    )
    if active_exec is not None:
        db.rollback()
        raise ReconciliationLeaseConflictError(
            f"Run {run_id} has an active execution lease."
        )

    token = uuid.uuid4()
    interval_expr = func.make_interval(0, 0, 0, 0, 0, 0, lease_seconds)
    stmt = (
        update(Run)
        .where(
            Run.id == run_id,
            Run.status.in_([RunStatus.ERROR.value, RunStatus.COMPLETED.value]),
            or_(
                Run.reconciling_worker_id.is_(None),
                Run.reconciling_expires_at < func.now(),
            ),
        )
        .values(
            lease_generation=Run.lease_generation + 1,
            reconciling_worker_id=worker_id,
            reconciling_token=token,
            reconciling_expires_at=func.now() + interval_expr,
        )
        .returning(Run.lease_generation)
    )
    gen = db.scalar(stmt)
    if gen is None:
        db.rollback()
        raise ReconciliationLeaseConflictError(
            f"Run {run_id} already has an active reconciliation lease."
        )
    db.commit()
    return ReconciliationLease(
        run_id=run_id, worker_id=worker_id, token=token, generation=int(gen)
    )


def renew_reconciliation_lease(
    db: Session,
    lease: ReconciliationLease,
    *,
    lease_seconds: float = DEFAULT_RECONCILE_LEASE_SECONDS,
) -> datetime:
    """Conditionally renew an active reconciliation lease."""
    interval_expr = func.make_interval(0, 0, 0, 0, 0, 0, lease_seconds)
    stmt = (
        update(Run)
        .where(
            Run.id == lease.run_id,
            Run.reconciling_worker_id == lease.worker_id,
            Run.reconciling_token == lease.token,
            Run.lease_generation == lease.generation,
            Run.reconciling_expires_at >= func.now(),
            Run.status.in_([RunStatus.ERROR.value, RunStatus.COMPLETED.value]),
        )
        .values(reconciling_expires_at=func.now() + interval_expr)
        .returning(Run.reconciling_expires_at)
    )
    new_exp = db.scalar(stmt)
    db.commit()
    if new_exp is None:
        raise ReconciliationLeaseLostError(
            f"Reconciliation lease lost for run {lease.run_id} (token={lease.token})."
        )
    return new_exp


def classify_effect(
    eff: EffectSnapshot,
    *,
    simulator_available: bool,
    snapshot_complete: bool,
    observed_fence_generation: int | None,
    idempotency_lookup: dict[str, Any] | None,
    expected_run_id: uuid.UUID,
) -> ClassificationResult:
    """Deterministic classification procedure matching ALPHA_2_3_RECOVERY_DESIGN.md."""
    if eff.status == EffectStatus.PROPOSED.value:
        if (
            eff.submitted_lease_generation is None
            and eff.request_hash is None
            and not eff.has_http_submitted_event
        ):
            return ClassificationResult(
                classification="confirmed_not_applied",
                reason="PROPOSED pre-SUBMITTED invariant holds; request was never dispatched.",
                observed_fence_generation=observed_fence_generation,
                snapshot_complete=snapshot_complete,
            )
        return ClassificationResult(
            classification="ambiguous",
            reason="PROPOSED effect lacks clean pre-SUBMITTED invariant.",
            observed_fence_generation=observed_fence_generation,
            snapshot_complete=snapshot_complete,
        )

    if eff.status == EffectStatus.CONFIRMED.value:
        if not simulator_available or not snapshot_complete:
            return ClassificationResult(
                classification="unable_to_inspect",
                reason="Historical CONFIRMED preserved; later simulator inspection unavailable.",
                observed_fence_generation=observed_fence_generation,
                snapshot_complete=snapshot_complete,
            )
        if idempotency_lookup is not None:
            obs_hash = idempotency_lookup.get("request_hash")
            res_exists = bool(idempotency_lookup.get("resource_exists"))
            res_run_id = idempotency_lookup.get("resource_run_id")
            res_id_raw = idempotency_lookup.get("resource_id")
            res_id = uuid.UUID(res_id_raw) if res_id_raw else None
            if (
                not res_exists
                or (res_run_id and uuid.UUID(res_run_id) != expected_run_id)
                or (eff.request_hash and obs_hash != eff.request_hash)
            ):
                return ClassificationResult(
                    classification="conflicting_evidence",
                    reason="CONFIRMED effect conflicts with current simulator state.",
                    observed_request_hash=obs_hash,
                    observed_resource_id=res_id,
                    resource_exists=res_exists,
                    observed_fence_generation=observed_fence_generation,
                    snapshot_complete=snapshot_complete,
                )
            return ClassificationResult(
                classification="confirmed_applied",
                reason="CONFIRMED effect verified against simulator idempotency record.",
                observed_request_hash=obs_hash,
                observed_resource_id=res_id,
                resource_exists=res_exists,
                observed_fence_generation=observed_fence_generation,
                snapshot_complete=snapshot_complete,
            )
        return ClassificationResult(
            classification="confirmed_applied",
            reason="Historical CONFIRMED response recorded.",
            observed_fence_generation=observed_fence_generation,
            snapshot_complete=snapshot_complete,
        )

    if eff.status == EffectStatus.FAILED.value:
        if eff.evidence.get("error_type") == "connect_error":
            return ClassificationResult(
                classification="confirmed_not_applied",
                reason="Definitive pre-send ConnectError; request never reached simulator.",
                observed_fence_generation=observed_fence_generation,
                snapshot_complete=snapshot_complete,
            )
        if not simulator_available or not snapshot_complete:
            return ClassificationResult(
                classification="unable_to_inspect",
                reason="Simulator unavailable or incomplete snapshot while auditing FAILED effect.",
                observed_fence_generation=observed_fence_generation,
                snapshot_complete=snapshot_complete,
            )
        status_code = eff.evidence.get("status_code")
        if status_code == 409:
            if idempotency_lookup is not None and eff.request_hash:
                obs_hash = idempotency_lookup.get("request_hash")
                if obs_hash != eff.request_hash:
                    return ClassificationResult(
                        classification="conflicting_evidence",
                        reason="HTTP 409 verified idempotency-key payload conflict (hash mismatch).",
                        observed_request_hash=obs_hash,
                        observed_fence_generation=observed_fence_generation,
                        snapshot_complete=snapshot_complete,
                    )
            return ClassificationResult(
                classification="ambiguous",
                reason="HTTP 409 without verified idempotency-key payload conflict.",
                observed_fence_generation=observed_fence_generation,
                snapshot_complete=snapshot_complete,
            )
        fence_sufficient = (
            eff.submitted_lease_generation is not None
            and observed_fence_generation is not None
            and observed_fence_generation > eff.submitted_lease_generation
        )
        if status_code in (400, 422) and idempotency_lookup is None and fence_sufficient:
            return ClassificationResult(
                classification="confirmed_not_applied",
                reason=f"HTTP {status_code} rejection with absent record post-fence.",
                observed_fence_generation=observed_fence_generation,
                snapshot_complete=snapshot_complete,
            )
        return ClassificationResult(
            classification="ambiguous",
            reason="FAILED effect lacks sufficient post-fence proof of non-application.",
            observed_fence_generation=observed_fence_generation,
            snapshot_complete=snapshot_complete,
        )

    # SUBMITTED or UNKNOWN
    if not simulator_available or not snapshot_complete:
        return ClassificationResult(
            classification="unable_to_inspect",
            reason="Simulator unavailable or incomplete snapshot.",
            observed_fence_generation=observed_fence_generation,
            snapshot_complete=snapshot_complete,
        )

    if eff.idempotency_key is None:
        return ClassificationResult(
            classification="ambiguous",
            reason="Unkeyed SUBMITTED/UNKNOWN effect cannot prove causation or absence.",
            observed_fence_generation=observed_fence_generation,
            snapshot_complete=snapshot_complete,
        )

    if idempotency_lookup is not None:
        obs_hash = idempotency_lookup.get("request_hash")
        res_exists = bool(idempotency_lookup.get("resource_exists"))
        res_run_id = idempotency_lookup.get("resource_run_id")
        res_id_raw = idempotency_lookup.get("resource_id")
        res_id = uuid.UUID(res_id_raw) if res_id_raw else None

        if (
            not res_exists
            or (res_run_id and uuid.UUID(res_run_id) != expected_run_id)
            or (eff.request_hash is not None and obs_hash != eff.request_hash)
        ):
            return ClassificationResult(
                classification="conflicting_evidence",
                reason="Idempotency record has hash mismatch, missing resource, or wrong run_id.",
                observed_request_hash=obs_hash,
                observed_resource_id=res_id,
                resource_exists=res_exists,
                observed_fence_generation=observed_fence_generation,
                snapshot_complete=snapshot_complete,
            )
        return ClassificationResult(
            classification="confirmed_applied",
            reason="Idempotency record, request_hash, and resource existence verified.",
            observed_request_hash=obs_hash,
            observed_resource_id=res_id,
            resource_exists=res_exists,
            observed_fence_generation=observed_fence_generation,
            snapshot_complete=snapshot_complete,
        )

    fence_sufficient = (
        eff.submitted_lease_generation is not None
        and observed_fence_generation is not None
        and observed_fence_generation > eff.submitted_lease_generation
    )
    if eff.status == EffectStatus.SUBMITTED.value and fence_sufficient:
        return ClassificationResult(
            classification="confirmed_not_applied",
            reason="No idempotency record found after simulator fence advanced past submitted generation.",
            observed_fence_generation=observed_fence_generation,
            snapshot_complete=snapshot_complete,
        )

    return ClassificationResult(
        classification="ambiguous",
        reason="Absent idempotency record without sufficient post-fence proof.",
        observed_fence_generation=observed_fence_generation,
        snapshot_complete=snapshot_complete,
    )


def persist_reconciliations(
    db: Session,
    lease: ReconciliationLease,
    snapshots: list[EffectSnapshot],
    results: dict[uuid.UUID, ClassificationResult],
    *,
    inspected_at: datetime,
) -> list[EffectReconciliation]:
    """TX 2: 11-step atomic reconciliation persistence."""
    run = db.scalar(select(Run).where(Run.id == lease.run_id).with_for_update())
    if (
        run is None
        or run.reconciling_worker_id != lease.worker_id
        or run.reconciling_token != lease.token
        or run.lease_generation != lease.generation
        or run.status not in (RunStatus.ERROR.value, RunStatus.COMPLETED.value)
    ):
        db.rollback()
        raise ReconciliationLeaseLostError(
            f"Reconciliation ownership lost before TX 2 for run {lease.run_id}."
        )

    valid_lease = db.scalar(
        select(Run.id).where(
            Run.id == lease.run_id,
            Run.reconciling_expires_at >= func.now(),
        )
    )
    if valid_lease is None:
        db.rollback()
        raise ReconciliationLeaseLostError(
            f"Reconciliation lease expired before TX 2 for run {lease.run_id}."
        )

    locked_effects = db.scalars(
        select(Effect)
        .where(Effect.run_id == lease.run_id)
        .order_by(Effect.id.asc())
        .with_for_update()
    ).all()
    effect_map = {e.id: e for e in locked_effects}

    created: list[EffectReconciliation] = []
    for snap in snapshots:
        eff = effect_map.get(snap.id)
        if eff is None or eff.status != snap.status:
            db.rollback()
            raise ReconciliationLeaseLostError(
                f"Effect {snap.id} status changed during reconciliation."
            )
        max_attempt = (
            db.scalar(
                select(func.coalesce(func.max(EffectReconciliation.attempt_num), 0)).where(
                    EffectReconciliation.effect_id == eff.id
                )
            )
            or 0
        )
        res = results[eff.id]
        rec = EffectReconciliation(
            effect_id=eff.id,
            run_id=lease.run_id,
            attempt_num=int(max_attempt) + 1,
            reconciling_token=lease.token,
            reconciliation_generation=lease.generation,
            original_effect_status=eff.status,
            logical_operation_id=eff.logical_operation_id,
            submitted_lease_generation=eff.submitted_lease_generation,
            idempotency_key=eff.idempotency_key,
            expected_request_hash=eff.request_hash,
            observed_request_hash=res.observed_request_hash,
            observed_resource_id=res.observed_resource_id,
            resource_exists=res.resource_exists,
            observed_fence_generation=res.observed_fence_generation,
            snapshot_complete=res.snapshot_complete,
            inspector_used=INSPECTOR_USED,
            inspector_version=INSPECTOR_VERSION,
            decision_rule_version=DECISION_RULE_VERSION,
            classification=res.classification,
            reason=res.reason,
            evidence_observed={
                "run_id": str(lease.run_id),
                "effect_id": str(eff.id),
                "logical_operation_id": str(eff.logical_operation_id),
                "attempt": eff.attempt,
                "submitted_by_worker_id": (
                    str(eff.submitted_by_worker_id)
                    if eff.submitted_by_worker_id
                    else None
                ),
                "submitted_lease_generation": eff.submitted_lease_generation,
                "idempotency_key": eff.idempotency_key,
                "expected_request_hash": eff.request_hash,
                "observed_request_hash": res.observed_request_hash,
                "simulator_resource_id": (
                    str(res.observed_resource_id) if res.observed_resource_id else None
                ),
                "resource_exists": res.resource_exists,
                "observed_fence_generation": res.observed_fence_generation,
                "snapshot_complete": res.snapshot_complete,
                "inspected_at": inspected_at.isoformat(),
                "inspector_version": INSPECTOR_VERSION,
            },
            inspected_at=inspected_at,
        )
        db.add(rec)
        created.append(rec)

    run.reconciling_worker_id = None
    run.reconciling_token = None
    run.reconciling_expires_at = None
    db.commit()
    for rec in created:
        db.refresh(rec)
    return created


class ReconciliationService:
    """Orchestrates TX 1 -> external HTTP inspection -> TX 2."""

    def __init__(self, *, http_client: httpx.Client | None = None) -> None:
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            base_url=settings.simulator_base_url.rstrip("/"),
            timeout=httpx.Timeout(connect=3.0, read=5.0, write=5.0, pool=5.0),
            transport=httpx.HTTPTransport(retries=0),
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def reconcile_run(
        self,
        db: Session,
        run_id: uuid.UUID,
        *,
        worker_id: uuid.UUID | None = None,
    ) -> list[EffectReconciliation]:
        wid = worker_id or uuid.uuid4()
        lease = claim_reconciliation_lease(db, run_id, wid)

        effects = db.scalars(
            select(Effect).where(Effect.run_id == run_id).order_by(Effect.id.asc())
        ).all()
        has_http_submitted = (
            db.scalar(
                select(Event.id).where(
                    Event.run_id == run_id, Event.event_type == "HTTP_REQUEST_SUBMITTED"
                )
            )
            is not None
        )
        snapshots = [
            EffectSnapshot(
                id=e.id,
                status=e.status,
                logical_operation_id=e.logical_operation_id,
                attempt=e.attempt,
                idempotency_key=e.idempotency_key,
                submitted_by_worker_id=e.submitted_by_worker_id,
                submitted_lease_generation=e.submitted_lease_generation,
                request_hash=e.request_hash,
                evidence=dict(e.evidence or {}),
                has_http_submitted_event=has_http_submitted,
            )
            for e in effects
        ]

        # External HTTP inspection outside DB transaction
        simulator_available = True
        snapshot_complete = True
        observed_fence: int | None = None
        idemp_by_key: dict[str, dict[str, Any]] = {}

        try:
            fence_resp = self._client.post(
                "/admin/fence",
                headers={
                    "X-Forge-Admin": "true",
                    "X-Forge-Run-Id": str(run_id),
                    "X-Forge-Lease-Generation": str(lease.generation),
                },
            )
            fence_resp.raise_for_status()
            observed_fence = fence_resp.json().get("registered_generation")
        except (httpx.HTTPError, ValueError) as exc:
            raise ReconciliationLeaseConflictError(
                f"Simulator fence registration failed for run {run_id}: {exc}"
            ) from exc

        try:
            state_resp = self._client.get(
                "/admin/state?limit=1000&offset=0",
                headers={"X-Forge-Run-Id": str(run_id)},
            )
            state_resp.raise_for_status()
            state_body = state_resp.json()
            observed_fence = state_body.get("max_fence_generation", observed_fence)
            snapshot_complete = not bool(state_body.get("has_more", False))
            for rec in state_body.get("idempotency_records", []):
                idemp_by_key[rec["idempotency_key"]] = rec
        except (httpx.HTTPError, ValueError):
            simulator_available = False
            snapshot_complete = False

        inspected_at = datetime.now(timezone.utc)
        results = {
            snap.id: classify_effect(
                snap,
                simulator_available=simulator_available,
                snapshot_complete=snapshot_complete,
                observed_fence_generation=observed_fence,
                idempotency_lookup=(
                    idemp_by_key.get(snap.idempotency_key)
                    if snap.idempotency_key
                    else None
                ),
                expected_run_id=run_id,
            )
            for snap in snapshots
        }
        return persist_reconciliations(
            db, lease, snapshots, results, inspected_at=inspected_at
        )
