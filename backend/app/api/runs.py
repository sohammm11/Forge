from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.adapters.simulator_adapter import SimulatorAdapter, SimulatorUnavailableError
from app.core.config import settings
from app.database.models import AssertionResult, Effect, EffectReconciliation, Event, Run
from app.database.session import get_db
from app.execution.reconciliation import (
    ReconciliationLeaseConflictError,
    ReconciliationLeaseLostError,
    ReconciliationService,
)
from app.execution.runner import recover_stale_runs
from app.schemas.experiments import (
    AssertionResultResponse,
    EffectReconciliationResponse,
    EffectResponse,
    EventResponse,
    ReconciliationListResponse,
    RunListResponse,
    RunResponse,
    SimulatorStateResponse,
)

router = APIRouter(prefix="/runs", tags=["runs"])
reconciliations_router = APIRouter(prefix="/reconciliations", tags=["reconciliations"])


@router.get("", response_model=RunListResponse)
def list_runs(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> RunListResponse:
    """List recent runs across all experiments with global pass/fail counts."""
    agg = db.execute(
        select(
            func.count(Run.id),
            func.coalesce(func.sum(case((Run.passed.is_(True), 1), else_=0)), 0),
            func.coalesce(func.sum(case((Run.passed.is_(False), 1), else_=0)), 0),
        )
    ).one()
    total, passed_count, failed_count = int(agg[0]), int(agg[1]), int(agg[2])

    runs = db.scalars(
        select(Run)
        .order_by(Run.started_at.desc(), Run.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return RunListResponse(
        items=[RunResponse.model_validate(r) for r in runs],
        total=total,
        passed_count=passed_count,
        failed_count=failed_count,
        limit=limit,
        offset=offset,
    )


@router.post("/recover-stale", response_model=dict[str, list[UUID]])
def recover_stale_runs_endpoint(
    db: Session = Depends(get_db),
) -> dict[str, list[UUID]]:
    """Detect and mark expired RUNNING runs as interrupted without touching simulator state."""
    recovered_ids = recover_stale_runs(db)
    return {"recovered_run_ids": recovered_ids}


def _get_run_or_404(db: Session, run_id: UUID) -> Run:
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Run not found",
        )
    return run


@router.get("/{run_id}", response_model=RunResponse)
def get_run(
    run_id: UUID,
    db: Session = Depends(get_db),
) -> RunResponse:
    """Retrieve a Run summary by ID."""
    return RunResponse.model_validate(_get_run_or_404(db, run_id))


@router.get("/{run_id}/events", response_model=list[EventResponse])
def get_run_events(
    run_id: UUID,
    db: Session = Depends(get_db),
) -> list[EventResponse]:
    """Retrieve strictly ordered Event Journal records for a Run."""
    _get_run_or_404(db, run_id)
    events = db.scalars(
        select(Event).where(Event.run_id == run_id).order_by(Event.sequence_num.asc())
    ).all()
    return [EventResponse.model_validate(e) for e in events]


@router.get("/{run_id}/effects", response_model=list[EffectResponse])
def get_run_effects(
    run_id: UUID,
    db: Session = Depends(get_db),
) -> list[EffectResponse]:
    """Retrieve Effect Journal records for a Run."""
    _get_run_or_404(db, run_id)
    effects = db.scalars(
        select(Effect).where(Effect.run_id == run_id).order_by(Effect.created_at.asc())
    ).all()
    return [EffectResponse.model_validate(e) for e in effects]


@router.get("/{run_id}/assertions", response_model=list[AssertionResultResponse])
def get_run_assertions(
    run_id: UUID,
    db: Session = Depends(get_db),
) -> list[AssertionResultResponse]:
    """Retrieve Correctness Engine assertion results for a Run."""
    _get_run_or_404(db, run_id)
    results = db.scalars(
        select(AssertionResult)
        .where(AssertionResult.run_id == run_id)
        .order_by(AssertionResult.created_at.asc())
    ).all()
    return [AssertionResultResponse.model_validate(r) for r in results]


@router.post("/{run_id}/reconcile", tags=["runs"])
def reconcile_run_endpoint(
    run_id: UUID,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Reconcile interrupted or uncertain effects for a run without mutating Effect.status."""
    service = ReconciliationService()
    try:
        records = service.reconcile_run(db, run_id)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except (ReconciliationLeaseConflictError, ReconciliationLeaseLostError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    finally:
        service.close()

    return {
        "run_id": str(run_id),
        "reconciled_count": len(records),
        "reconciliations": [
            {
                "id": str(r.id),
                "effect_id": str(r.effect_id),
                "attempt_num": r.attempt_num,
                "classification": r.classification,
                "reason": r.reason,
            }
            for r in records
        ],
    }


@router.get("/{run_id}/reconciliations", response_model=ReconciliationListResponse)
def list_run_reconciliations(
    run_id: UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> ReconciliationListResponse:
    """Retrieve persisted reconciliation history for a Run without mutating records."""
    _get_run_or_404(db, run_id)
    total = db.scalar(
        select(func.count(EffectReconciliation.id)).where(
            EffectReconciliation.run_id == run_id
        )
    ) or 0
    rows = db.scalars(
        select(EffectReconciliation)
        .where(EffectReconciliation.run_id == run_id)
        .order_by(EffectReconciliation.created_at.asc(), EffectReconciliation.id.asc())
        .limit(limit)
        .offset(offset)
    ).all()
    return ReconciliationListResponse(
        items=[EffectReconciliationResponse.model_validate(r) for r in rows],
        total=int(total),
        limit=limit,
        offset=offset,
    )


@router.get("/{run_id}/simulator-state", response_model=SimulatorStateResponse)
def get_run_simulator_state(
    run_id: UUID,
    db: Session = Depends(get_db),
) -> SimulatorStateResponse:
    """Read-only proxy for run-scoped simulator state inspection."""
    _get_run_or_404(db, run_id)
    adapter = SimulatorAdapter(base_url=settings.simulator_base_url, run_id=run_id)
    try:
        state = adapter.inspect_external_state()
    except SimulatorUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Simulator unavailable: {exc}",
        ) from exc
    finally:
        adapter.close()

    return SimulatorStateResponse(
        run_id=run_id,
        resources=list(state.get("resources", [])),
        idempotency_records=list(state.get("idempotency_records", [])),
        max_fence_generation=state.get("max_fence_generation"),
        snapshot_id=state.get("snapshot_id"),
        snapshot_complete=bool(state.get("snapshot_complete", True)),
    )


@reconciliations_router.get("", response_model=ReconciliationListResponse)
def list_global_reconciliations(
    classification: Literal[
        "confirmed_applied",
        "confirmed_not_applied",
        "ambiguous",
        "conflicting_evidence",
        "unable_to_inspect",
    ]
    | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> ReconciliationListResponse:
    """List persisted reconciliation records across all runs with optional classification filter."""
    filters = []
    if classification:
        filters.append(EffectReconciliation.classification == classification)

    total = (
        db.scalar(
            select(func.count(EffectReconciliation.id)).where(*filters)
        )
        or 0
    )
    rows = db.scalars(
        select(EffectReconciliation)
        .where(*filters)
        .order_by(EffectReconciliation.created_at.desc(), EffectReconciliation.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return ReconciliationListResponse(
        items=[EffectReconciliationResponse.model_validate(r) for r in rows],
        total=int(total),
        limit=limit,
        offset=offset,
    )
