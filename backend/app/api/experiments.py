from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.database.models import Experiment, Run
from app.database.session import get_db
from app.execution.runner import ConcurrentRunNotSupportedError, ExecutionRunner
from app.schemas.experiments import (
    CreateExperimentRequest,
    ExperimentListItemResponse,
    ExperimentListResponse,
    ExperimentResponse,
    RunListResponse,
    RunResponse,
)

router = APIRouter(prefix="/experiments", tags=["experiments"])


@router.get("", response_model=ExperimentListResponse)
def list_experiments(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> ExperimentListResponse:
    """List experiments ordered by creation time descending with run summaries."""
    total = db.scalar(select(func.count(Experiment.id))) or 0
    experiments = db.scalars(
        select(Experiment)
        .order_by(Experiment.created_at.desc(), Experiment.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    if not experiments:
        return ExperimentListResponse(items=[], total=total, limit=limit, offset=offset)

    exp_ids = [exp.id for exp in experiments]

    # Batched run_count per experiment (no N+1)
    counts_rows = db.execute(
        select(Run.experiment_id, func.count(Run.id))
        .where(Run.experiment_id.in_(exp_ids))
        .group_by(Run.experiment_id)
    ).all()
    run_counts = {exp_id: count for exp_id, count in counts_rows}

    # Batched latest_run_status per experiment using PostgreSQL DISTINCT ON (no N+1)
    latest_rows = db.execute(
        select(Run.experiment_id, Run.status)
        .where(Run.experiment_id.in_(exp_ids))
        .distinct(Run.experiment_id)
        .order_by(Run.experiment_id, Run.started_at.desc(), Run.id.desc())
    ).all()
    latest_statuses = {exp_id: run_status for exp_id, run_status in latest_rows}

    items = [
        ExperimentListItemResponse(
            id=exp.id,
            name=exp.name,
            workload_type=exp.workload_type,
            workload_config=exp.workload_config,
            fault_config=exp.fault_config,
            assertions_config=exp.assertions_config,
            created_at=exp.created_at,
            run_count=run_counts.get(exp.id, 0),
            latest_run_status=latest_statuses.get(exp.id),
        )
        for exp in experiments
    ]
    return ExperimentListResponse(items=items, total=total, limit=limit, offset=offset)


@router.post(
    "",
    response_model=ExperimentResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_experiment(
    payload: CreateExperimentRequest,
    db: Session = Depends(get_db),
) -> ExperimentResponse:
    """Persist a new Experiment configuration in PostgreSQL."""
    experiment = Experiment(
        name=payload.name,
        workload_type=payload.workload_type,
        workload_config=payload.workload_config,
        fault_config=payload.fault_config.model_dump(),
        assertions_config=payload.assertions_config.model_dump(),
    )
    db.add(experiment)
    db.commit()
    db.refresh(experiment)
    return ExperimentResponse.model_validate(experiment)


@router.get("/{experiment_id}/runs", response_model=RunListResponse)
def list_experiment_runs(
    experiment_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> RunListResponse:
    """List runs for a specific experiment ordered by start time descending."""
    if db.get(Experiment, experiment_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Experiment not found",
        )

    agg = db.execute(
        select(
            func.count(Run.id),
            func.coalesce(func.sum(case((Run.passed.is_(True), 1), else_=0)), 0),
            func.coalesce(func.sum(case((Run.passed.is_(False), 1), else_=0)), 0),
        ).where(Run.experiment_id == experiment_id)
    ).one()
    total, passed_count, failed_count = int(agg[0]), int(agg[1]), int(agg[2])

    runs = db.scalars(
        select(Run)
        .where(Run.experiment_id == experiment_id)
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


@router.get("/{experiment_id}", response_model=ExperimentResponse)
def get_experiment(
    experiment_id: UUID,
    db: Session = Depends(get_db),
) -> ExperimentResponse:
    """Retrieve an Experiment configuration by ID."""
    experiment = db.get(Experiment, experiment_id)
    if experiment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Experiment not found",
        )
    return ExperimentResponse.model_validate(experiment)


@router.get("/{experiment_id}/runs", response_model=RunListResponse)
def list_experiment_runs(
    experiment_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> RunListResponse:
    """List runs for a specific experiment ordered by start time descending."""
    if db.get(Experiment, experiment_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Experiment not found",
        )

    agg = db.execute(
        select(
            func.count(Run.id),
            func.coalesce(func.sum(case((Run.passed.is_(True), 1), else_=0)), 0),
            func.coalesce(func.sum(case((Run.passed.is_(False), 1), else_=0)), 0),
        ).where(Run.experiment_id == experiment_id)
    ).one()
    total, passed_count, failed_count = int(agg[0]), int(agg[1]), int(agg[2])

    runs = db.scalars(
        select(Run)
        .where(Run.experiment_id == experiment_id)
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


@router.post(
    "/{experiment_id}/runs",
    response_model=RunResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_run(
    experiment_id: UUID,
    db: Session = Depends(get_db),
) -> RunResponse:
    """Execute an Experiment run against the Simulated External Service."""
    experiment = db.get(Experiment, experiment_id)
    if experiment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Experiment not found",
        )

    runner = ExecutionRunner()
    try:
        run = runner.run_experiment(db, experiment)
    except ConcurrentRunNotSupportedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return RunResponse.model_validate(run)
